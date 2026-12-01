from datetime import datetime
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Prefetch, Q, Sum
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone

from .models import (
    Alojamiento,
    Habitacion,
    Huesped,
    Pago,
    PerfilUsuario,
    Reserva,
    Servicio,
    ServicioReserva,
    TipoHabitacion,
)


def _resolver_usuario_por_identificador(identificador):
    identificador = (identificador or "").strip()
    if not identificador:
        return None
    user = User.objects.filter(username__iexact=identificador).first()
    if user:
        return user
    return User.objects.filter(email__iexact=identificador).order_by("id").first()


def _obtener_nombre_rol(user):
    if user.is_superuser:
        return "ADMINISTRADOR"
    try:
        perfil = user.perfilusuario
        if perfil and perfil.rol and perfil.rol.nombre:
            return perfil.rol.nombre.strip().upper()
    except PerfilUsuario.DoesNotExist:
        pass
    if user.is_staff:
        return "ADMINISTRADOR"
    return "CLIENTE"


def _redirigir_segun_rol(rol_nombre):
    if rol_nombre in ("ADMINISTRADOR", "GERENTE"):
        return redirect("dashboard")
    if rol_nombre == "RECEPCIONISTA":
        return redirect("recepcion")
    return redirect("index")


def _parsear_fecha(valor):
    if not valor:
        return None
    try:
        return datetime.strptime(valor.strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _recalcular_valor_total_reserva(reserva):
    noches = 1
    if reserva.fecha_entrada and reserva.fecha_salida and reserva.fecha_salida > reserva.fecha_entrada:
        noches = (reserva.fecha_salida - reserva.fecha_entrada).days

    tarifa_base = (
        reserva.habitacion.tipo.precio_noche
        if reserva.habitacion and reserva.habitacion.tipo
        else Decimal("0.00")
    )
    total_alojamiento = tarifa_base * Decimal(noches)
    total_servicios = (
        reserva.items_servicio.aggregate(total=Sum("subtotal"))["total"]
        or Decimal("0.00")
    )
    reserva.valor_total = total_alojamiento + total_servicios
    reserva.save(update_fields=["valor_total"])
    return reserva.valor_total


def _adjuntar_resumen_financiero(reservas):
    lista = list(reservas)
    for res in lista:
        pagos_qs = getattr(res, "pagos_ordenados", None)
        if pagos_qs is not None:
            pagos_lista = list(pagos_qs)
            total_pagado = sum((p.monto for p in pagos_lista), Decimal("0.00"))
        else:
            total_pagado = res.pagos.aggregate(total=Sum("monto"))["total"] or Decimal("0.00")

        total_reserva = res.valor_total or Decimal("0.00")
        saldo = total_reserva - total_pagado
        res.valor_pagado_calc = total_pagado
        res.saldo_pendiente_calc = saldo if saldo > Decimal("0.00") else Decimal("0.00")
    return lista


def _aplicar_filtros_reservas(request, queryset):
    q = (request.GET.get("q") or "").strip()
    estado = (request.GET.get("estado") or "").strip()
    saldo_filtro = (request.GET.get("saldo") or "").strip()
    fecha_desde_str = (request.GET.get("fecha_desde") or "").strip()
    fecha_hasta_str = (request.GET.get("fecha_hasta") or "").strip()

    estados_validos = {choice[0] for choice in Reserva.Estado.choices}
    if estado not in estados_validos:
        estado = ""

    if saldo_filtro not in ("CON_SALDO", "PAGADA"):
        saldo_filtro = ""

    fecha_desde = _parsear_fecha(fecha_desde_str)
    fecha_hasta = _parsear_fecha(fecha_hasta_str)

    if q:
        q_limpio = q.lstrip("#").strip()
        condiciones = (
            Q(huesped__nombres__icontains=q)
            | Q(huesped__apellidos__icontains=q)
            | Q(huesped__numero_documento__icontains=q)
            | Q(habitacion__numero__icontains=q)
        )
        if q_limpio.isdigit():
            condiciones = condiciones | Q(pk=int(q_limpio))
        queryset = queryset.filter(condiciones)

    if estado:
        queryset = queryset.filter(estado=estado)

    if fecha_desde:
        queryset = queryset.filter(fecha_entrada__gte=fecha_desde)

    if fecha_hasta:
        queryset = queryset.filter(fecha_salida__lte=fecha_hasta)

    reservas_con_finanzas = _adjuntar_resumen_financiero(queryset)

    if saldo_filtro == "CON_SALDO":
        reservas_con_finanzas = [r for r in reservas_con_finanzas if r.saldo_pendiente_calc > Decimal("0.00")]
    elif saldo_filtro == "PAGADA":
        reservas_con_finanzas = [r for r in reservas_con_finanzas if r.saldo_pendiente_calc <= Decimal("0.00")]

    total_filtrado_valor = sum((r.valor_total or Decimal("0.00") for r in reservas_con_finanzas), Decimal("0.00"))
    total_filtrado_pagado = sum((r.valor_pagado_calc for r in reservas_con_finanzas), Decimal("0.00"))
    total_filtrado_saldo = sum((r.saldo_pendiente_calc for r in reservas_con_finanzas), Decimal("0.00"))

    params = request.GET.copy()
    params.pop("page", None)
    querystring_filtros = params.urlencode()

    filtros_activos = bool(q or estado or saldo_filtro or fecha_desde_str or fecha_hasta_str)

    return reservas_con_finanzas, {
        "q": q,
        "estado": estado,
        "saldo_filtro": saldo_filtro,
        "fecha_desde": fecha_desde_str,
        "fecha_hasta": fecha_hasta_str,
        "filtros_activos": filtros_activos,
        "querystring_filtros": querystring_filtros,
        "total_resultados": len(reservas_con_finanzas),
        "total_filtrado_valor": total_filtrado_valor,
        "total_filtrado_pagado": total_filtrado_pagado,
        "total_filtrado_saldo": total_filtrado_saldo,
    }


def _buscar_habitacion_disponible(
    fecha_entrada,
    fecha_salida,
    cantidad_huespedes,
    tipo_id=None,
    precio_ref=None,
    habitacion_preferida_id=None,
):
    reservas_cruzadas = Reserva.objects.filter(
        fecha_entrada__lt=fecha_salida,
        fecha_salida__gt=fecha_entrada,
    ).exclude(estado__in=[Reserva.Estado.CANCELADA, Reserva.Estado.CHECK_OUT])
    habitaciones_ocupadas_ids = reservas_cruzadas.values_list("habitacion_id", flat=True)

    base_qs = Habitacion.objects.select_related("alojamiento", "tipo").filter(
        estado=Habitacion.Estado.DISPONIBLE,
        tipo__capacidad_maxima__gte=cantidad_huespedes,
    ).exclude(id__in=habitaciones_ocupadas_ids)

    if habitacion_preferida_id:
        hab_preferida = base_qs.filter(pk=habitacion_preferida_id).first()
        if hab_preferida:
            return hab_preferida

    if tipo_id:
        base_qs = base_qs.filter(tipo_id=tipo_id)
    elif precio_ref is not None:
        base_qs = base_qs.filter(tipo__precio_noche=precio_ref)

    return base_qs.order_by("piso", "numero").first()


def _validar_y_aplicar_estado_reserva(reserva, nuevo_estado):
    estado_actual = reserva.estado

    if nuevo_estado == Reserva.Estado.CHECK_IN and estado_actual == Reserva.Estado.CANCELADA:
        return False, "No se puede realizar check-in sobre una reserva cancelada."

    if nuevo_estado == Reserva.Estado.CHECK_OUT and estado_actual != Reserva.Estado.CHECK_IN:
        return False, "No se puede realizar check-out de una reserva que no tenga check-in previo."

    if estado_actual == Reserva.Estado.CHECK_OUT and nuevo_estado != Reserva.Estado.CHECK_OUT:
        return False, "La reserva ya finalizó con check-out y no puede cambiar de estado."

    reserva.estado = nuevo_estado
    reserva.full_clean()
    reserva.save()

    if reserva.habitacion:
        if nuevo_estado == Reserva.Estado.CHECK_IN:
            reserva.habitacion.estado = Habitacion.Estado.OCUPADA
            reserva.habitacion.save()
        elif nuevo_estado in (Reserva.Estado.CHECK_OUT, Reserva.Estado.CANCELADA):
            otras_activas = Reserva.objects.filter(
                habitacion=reserva.habitacion,
                estado=Reserva.Estado.CHECK_IN,
            ).exclude(pk=reserva.pk).exists()
            if not otras_activas:
                reserva.habitacion.estado = Habitacion.Estado.DISPONIBLE
                reserva.habitacion.save()

    return True, f"Reserva #{reserva.pk} actualizada a estado: {reserva.get_estado_display()}."


def _procesar_accion_operativa(request):
    accion = request.POST.get("accion", "").strip()
    es_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"

    if accion == "cambiar_estado_reserva":
        reserva_id = request.POST.get("reserva_id", "").strip()
        nuevo_estado = request.POST.get("nuevo_estado", "").strip()
        estados_validos = {choice[0] for choice in Reserva.Estado.choices}

        if not reserva_id.isdigit() or nuevo_estado not in estados_validos:
            msg = "Solicitud de cambio de estado no válida."
            if es_ajax:
                return JsonResponse({"ok": False, "error": msg}, status=400)
            messages.error(request, msg)
            return None

        try:
            with transaction.atomic():
                res = Reserva.objects.select_related("habitacion", "habitacion__tipo").filter(pk=int(reserva_id)).first()
                if not res:
                    msg = "La reserva seleccionada no existe."
                    if es_ajax:
                        return JsonResponse({"ok": False, "error": msg}, status=404)
                    messages.error(request, msg)
                    return None

                ok, msg = _validar_y_aplicar_estado_reserva(res, nuevo_estado)
                if not ok:
                    if es_ajax:
                        return JsonResponse({"ok": False, "error": msg}, status=400)
                    messages.error(request, msg)
                    return None
        except ValidationError as exc:
            msg = " ".join(exc.messages)
            if es_ajax:
                return JsonResponse({"ok": False, "error": msg}, status=400)
            messages.error(request, msg)
            return None

        if es_ajax:
            return JsonResponse({"ok": True, "message": msg, "estado": res.estado})
        messages.success(request, msg)
        return None

    elif accion == "editar_reserva":
        reserva_id = request.POST.get("reserva_id", "").strip()
        fecha_entrada = _parsear_fecha(request.POST.get("fecha_entrada", ""))
        fecha_salida = _parsear_fecha(request.POST.get("fecha_salida", ""))
        habitacion_id = request.POST.get("habitacion_id", "").strip()
        cantidad_str = request.POST.get("cantidad_huespedes", "").strip()

        if not reserva_id.isdigit():
            messages.error(request, "Reserva no válida para modificar.")
            return None

        try:
            cantidad_huespedes = int(cantidad_str)
        except ValueError:
            cantidad_huespedes = 0

        if not fecha_entrada or not fecha_salida or fecha_salida <= fecha_entrada:
            messages.error(request, "Verifica las fechas: la salida debe ser posterior a la entrada.")
            return None

        if cantidad_huespedes < 1:
            messages.error(request, "La cantidad de huéspedes debe ser al menos 1.")
            return None

        try:
            with transaction.atomic():
                res = Reserva.objects.select_related("habitacion", "habitacion__tipo").filter(pk=int(reserva_id)).first()
                if not res:
                    messages.error(request, "La reserva no existe.")
                    return None

                if res.estado in (Reserva.Estado.CANCELADA, Reserva.Estado.CHECK_OUT):
                    messages.error(request, "No se puede modificar una reserva cancelada o ya finalizada.")
                    return None

                hab_anterior = res.habitacion
                if habitacion_id.isdigit():
                    nueva_hab = Habitacion.objects.select_related("tipo").filter(pk=int(habitacion_id)).first()
                    if not nueva_hab:
                        messages.error(request, "La habitación seleccionada no existe.")
                        return None
                    res.habitacion = nueva_hab

                res.fecha_entrada = fecha_entrada
                res.fecha_salida = fecha_salida
                res.cantidad_huespedes = cantidad_huespedes

                noches = (fecha_salida - fecha_entrada).days
                tarifa_base = res.habitacion.tipo.precio_noche if res.habitacion and res.habitacion.tipo else Decimal("0.00")
                extras_servicios = res.items_servicio.aggregate(total=Sum("subtotal"))["total"] or Decimal("0.00")
                res.valor_total = (tarifa_base * Decimal(noches)) + extras_servicios

                res.full_clean()
                res.save()

                if hab_anterior and res.habitacion and hab_anterior.pk != res.habitacion.pk:
                    sigue_ocupada = Reserva.objects.filter(
                        habitacion=hab_anterior,
                        estado=Reserva.Estado.CHECK_IN,
                    ).exists()
                    if not sigue_ocupada and hab_anterior.estado == Habitacion.Estado.OCUPADA:
                        hab_anterior.estado = Habitacion.Estado.DISPONIBLE
                        hab_anterior.save()

            messages.success(request, f"Reserva #{res.pk} modificada correctamente.")
        except ValidationError as exc:
            for err in exc.messages:
                messages.error(request, err)

        return None

    elif accion == "agregar_servicio_reserva":
        reserva_id = request.POST.get("reserva_id", "").strip()
        servicio_id = request.POST.get("servicio_id", "").strip()
        cantidad_str = request.POST.get("cantidad_servicio", "1").strip()

        if not reserva_id.isdigit() or not servicio_id.isdigit():
            messages.error(request, "Selecciona una reserva y un servicio válidos.")
            return None

        try:
            cantidad = int(cantidad_str)
        except ValueError:
            cantidad = 0

        if cantidad < 1:
            messages.error(request, "La cantidad del servicio debe ser al menos 1.")
            return None

        with transaction.atomic():
            res = Reserva.objects.select_related("habitacion", "habitacion__tipo").filter(pk=int(reserva_id)).first()
            srv = Servicio.objects.filter(pk=int(servicio_id)).first()
            if not res or not srv:
                messages.error(request, "La reserva o el servicio seleccionado no existe.")
                return None

            if res.estado == Reserva.Estado.CANCELADA:
                messages.error(request, "No se pueden agregar servicios a una reserva cancelada.")
                return None

            item, creado = ServicioReserva.objects.get_or_create(
                reserva=res,
                servicio=srv,
                defaults={"cantidad": cantidad},
            )
            if not creado:
                item.cantidad += cantidad
            item.save()
            _recalcular_valor_total_reserva(res)

        messages.success(
            request,
            f"Servicio '{srv.nombre}' (x{item.cantidad}) asociado a la Reserva #{res.pk}. Total actualizado: ${res.valor_total:,.0f}.",
        )
        return None

    elif accion == "eliminar_servicio_reserva":
        item_id = request.POST.get("item_servicio_id", "").strip()
        if not item_id.isdigit():
            messages.error(request, "Servicio adicional no válido.")
            return None

        with transaction.atomic():
            item = ServicioReserva.objects.select_related("reserva", "servicio").filter(pk=int(item_id)).first()
            if not item:
                messages.error(request, "El servicio asociado no existe.")
                return None
            res = item.reserva
            nombre_srv = item.servicio.nombre
            item.delete()
            _recalcular_valor_total_reserva(res)

        messages.success(request, f"Se quitó '{nombre_srv}' de la Reserva #{res.pk}.")
        return None

    elif accion == "registrar_pago_reserva":
        reserva_id = request.POST.get("reserva_id", "").strip()
        monto_str = (request.POST.get("monto_pago", "") or "").strip().replace(",", ".")
        metodo_pago = request.POST.get("metodo_pago", Pago.Metodo.EFECTIVO).strip()
        observacion = request.POST.get("observacion_pago", "").strip()
        metodos_validos = {choice[0] for choice in Pago.Metodo.choices}

        if not reserva_id.isdigit():
            messages.error(request, "Selecciona una reserva válida para registrar el pago.")
            return None

        try:
            monto = Decimal(monto_str)
        except Exception:
            monto = Decimal("0.00")

        if monto <= Decimal("0.00"):
            messages.error(request, "El monto del pago o abono debe ser mayor a cero.")
            return None

        if metodo_pago not in metodos_validos:
            metodo_pago = Pago.Metodo.EFECTIVO

        with transaction.atomic():
            res = Reserva.objects.filter(pk=int(reserva_id)).first()
            if not res:
                messages.error(request, "La reserva seleccionada no existe.")
                return None

            if res.estado == Reserva.Estado.CANCELADA:
                messages.error(request, "No se pueden registrar pagos sobre una reserva cancelada.")
                return None

            pagado_actual = res.pagos.aggregate(total=Sum("monto"))["total"] or Decimal("0.00")
            saldo_actual = (res.valor_total or Decimal("0.00")) - pagado_actual
            if saldo_actual <= Decimal("0.00"):
                messages.error(request, f"La Reserva #{res.pk} ya no tiene saldo pendiente.")
                return None

            if monto > saldo_actual:
                messages.error(
                    request,
                    f"El monto (${monto:,.0f}) supera el saldo pendiente actual (${saldo_actual:,.0f}).",
                )
                return None

            Pago.objects.create(
                reserva=res,
                monto=monto,
                metodo_pago=metodo_pago,
                observacion=observacion or "Abono / pago registrado en operación",
            )
            nuevo_pagado = pagado_actual + monto
            nuevo_saldo = max(Decimal("0.00"), (res.valor_total or Decimal("0.00")) - nuevo_pagado)

        messages.success(
            request,
            f"Pago de ${monto:,.0f} registrado en Reserva #{res.pk}. Pagado: ${nuevo_pagado:,.0f} · Saldo pendiente: ${nuevo_saldo:,.0f}.",
        )
        return None

    elif accion == "cambiar_estado_habitacion":
        habitacion_id = request.POST.get("habitacion_id", "").strip()
        nuevo_estado_hab = request.POST.get("nuevo_estado_hab", "").strip()
        estados_hab_validos = {choice[0] for choice in Habitacion.Estado.choices}

        if not habitacion_id.isdigit() or nuevo_estado_hab not in estados_hab_validos:
            msg = "Estado de habitación no válido."
            if es_ajax:
                return JsonResponse({"ok": False, "error": msg}, status=400)
            messages.error(request, msg)
            return None

        hab = Habitacion.objects.filter(pk=int(habitacion_id)).first()
        if not hab:
            msg = "La habitación no existe."
            if es_ajax:
                return JsonResponse({"ok": False, "error": msg}, status=404)
            messages.error(request, msg)
            return None

        hab.estado = nuevo_estado_hab
        hab.save()
        msg = f"{hab} ahora está en estado: {hab.get_estado_display()}."
        if es_ajax:
            return JsonResponse({
                "ok": True,
                "message": msg,
                "habitacion_id": hab.pk,
                "estado": hab.estado,
                "estado_display": hab.get_estado_display(),
            })
        messages.success(request, msg)
        return None

    return None


def index(request):
    habitaciones = Habitacion.objects.select_related("alojamiento", "tipo").order_by("piso", "numero")
    tipos_habitacion = TipoHabitacion.objects.order_by("precio_noche", "nombre")
    alojamiento = Alojamiento.objects.first()
    return render(
        request,
        "vendor/index.html",
        {
            "habitaciones": habitaciones,
            "tipos_habitacion": tipos_habitacion,
            "alojamiento": alojamiento,
        },
    )


def login_view(request):
    if request.user.is_authenticated:
        return _redirigir_segun_rol(_obtener_nombre_rol(request.user))

    if request.method == "POST":
        identificador = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")
        recordar = request.POST.get("recordar") == "on"

        usuario_candidato = _resolver_usuario_por_identificador(identificador)
        username_para_auth = usuario_candidato.username if usuario_candidato else identificador

        user = authenticate(request, username=username_para_auth, password=password)

        if user is not None:
            if not user.is_active:
                messages.error(request, "Esta cuenta se encuentra inactiva.")
                return render(request, "login.html", {"identificador": identificador})

            login(request, user)
            if not recordar:
                request.session.set_expiry(0)

            rol_nombre = _obtener_nombre_rol(user)
            return _redirigir_segun_rol(rol_nombre)

        messages.error(request, "Correo/usuario o contraseña incorrectos.")
        return render(request, "login.html", {"identificador": identificador})

    return render(request, "login.html")


def logout_view(request):
    logout(request)
    return redirect("login")


@login_required(login_url="login")
def dashboard(request):
    rol_nombre = _obtener_nombre_rol(request.user)
    if rol_nombre == "RECEPCIONISTA":
        return redirect("recepcion")
    if rol_nombre not in ("ADMINISTRADOR", "GERENTE"):
        return redirect("index")

    if request.method == "POST":
        respuesta = _procesar_accion_operativa(request)
        if respuesta is not None:
            return respuesta
        return redirect("dashboard")

    hoy = timezone.localdate()
    habitaciones = Habitacion.objects.select_related("alojamiento", "tipo").order_by("piso", "numero")
    total_habitaciones = habitaciones.count()
    habitaciones_ocupadas = habitaciones.filter(estado=Habitacion.Estado.OCUPADA).count()
    habitaciones_disponibles = habitaciones.filter(estado=Habitacion.Estado.DISPONIBLE).count()

    porcentaje_ocupacion = int(round((habitaciones_ocupadas / total_habitaciones) * 100)) if total_habitaciones else 0

    reservas_base_qs = (
        Reserva.objects.select_related("huesped", "habitacion", "habitacion__tipo")
        .prefetch_related(
            "items_servicio__servicio",
            Prefetch("pagos", queryset=Pago.objects.order_by("-fecha_pago", "-id"), to_attr="pagos_ordenados"),
        )
        .order_by("-id")
    )
    reservas_filtradas, info_filtro = _aplicar_filtros_reservas(request, reservas_base_qs)
    paginator = Paginator(reservas_filtradas, 8)
    page_obj = paginator.get_page(request.GET.get("page"))

    servicios = Servicio.objects.select_related("alojamiento").order_by("nombre")
    checkins_hoy = Reserva.objects.filter(fecha_entrada=hoy).exclude(estado=Reserva.Estado.CANCELADA).count()
    checkouts_hoy = Reserva.objects.filter(fecha_salida=hoy).exclude(estado=Reserva.Estado.CANCELADA).count()

    ingresos_vigentes = (
        Reserva.objects.exclude(estado=Reserva.Estado.CANCELADA)
        .filter(estado__in=[Reserva.Estado.CONFIRMADA, Reserva.Estado.CHECK_IN, Reserva.Estado.CHECK_OUT])
        .aggregate(total=Sum("valor_total"))["total"]
        or Decimal("0.00")
    )

    total_recaudado = Pago.objects.aggregate(total=Sum("monto"))["total"] or Decimal("0.00")

    contexto = {
        "rol_usuario": rol_nombre,
        "hoy": hoy,
        "total_habitaciones": total_habitaciones,
        "habitaciones_ocupadas": habitaciones_ocupadas,
        "habitaciones_disponibles": habitaciones_disponibles,
        "porcentaje_ocupacion": porcentaje_ocupacion,
        "checkins_hoy": checkins_hoy,
        "checkouts_hoy": checkouts_hoy,
        "ingresos_vigentes": ingresos_vigentes,
        "total_recaudado": total_recaudado,
        "metodos_pago": Pago.Metodo.choices,
        "estados_reserva": Reserva.Estado.choices,
        "reservas": page_obj.object_list,
        "page_obj": page_obj,
        "servicios": servicios,
        "habitaciones": habitaciones,
        "total_huespedes": Huesped.objects.count(),
        **info_filtro,
    }
    return render(request, "dashboard.html", contexto)


@login_required(login_url="login")
def recepcion(request):
    rol_nombre = _obtener_nombre_rol(request.user)
    if rol_nombre in ("ADMINISTRADOR", "GERENTE"):
        return redirect("dashboard")
    if rol_nombre != "RECEPCIONISTA":
        return redirect("index")

    if request.method == "POST":
        respuesta = _procesar_accion_operativa(request)
        if respuesta is not None:
            return respuesta
        return redirect("recepcion")

    hoy = timezone.localdate()
    llegadas_pendientes_hoy = Reserva.objects.filter(
        fecha_entrada=hoy,
        estado__in=[Reserva.Estado.PENDIENTE, Reserva.Estado.CONFIRMADA],
    ).count()
    salidas_programadas_hoy = Reserva.objects.filter(
        fecha_salida=hoy,
        estado__in=[Reserva.Estado.CONFIRMADA, Reserva.Estado.CHECK_IN],
    ).count()

    habitaciones = Habitacion.objects.select_related("alojamiento", "tipo").order_by("piso", "numero")
    habitaciones_libres = habitaciones.filter(estado=Habitacion.Estado.DISPONIBLE).count()

    reservas_base_qs = (
        Reserva.objects.select_related("huesped", "habitacion", "habitacion__tipo")
        .prefetch_related(
            "items_servicio__servicio",
            Prefetch("pagos", queryset=Pago.objects.order_by("-fecha_pago", "-id"), to_attr="pagos_ordenados"),
        )
        .exclude(estado=Reserva.Estado.CANCELADA)
        .order_by("fecha_entrada", "-id")
    )
    reservas_filtradas, info_filtro = _aplicar_filtros_reservas(request, reservas_base_qs)
    paginator = Paginator(reservas_filtradas, 8)
    page_obj = paginator.get_page(request.GET.get("page"))

    servicios = Servicio.objects.select_related("alojamiento").order_by("nombre")

    contexto = {
        "rol_usuario": rol_nombre,
        "hoy": hoy,
        "llegadas_pendientes_hoy": llegadas_pendientes_hoy,
        "salidas_programadas_hoy": salidas_programadas_hoy,
        "habitaciones_libres": habitaciones_libres,
        "reservas_movimiento": page_obj.object_list,
        "page_obj": page_obj,
        "estados_reserva": Reserva.Estado.choices,
        "metodos_pago": Pago.Metodo.choices,
        "servicios": servicios,
        "habitaciones": habitaciones,
        **info_filtro,
    }
    return render(request, "recepcion.html", contexto)


def reserva(request):
    tipos_habitacion = TipoHabitacion.objects.order_by("precio_noche", "nombre")
    alojamiento = Alojamiento.objects.first()

    entrada_inicial = request.GET.get("entrada", "").strip()
    salida_inicial = request.GET.get("salida", "").strip()
    tipo_param = request.GET.get("tipo", "").strip()
    habitacion_param = request.GET.get("habitacion", "").strip()
    consulta_param = (request.GET.get("consulta") or "").strip()
    desde_param = (request.GET.get("desde") or request.POST.get("desde") or "").strip().lower()

    rol_actual = _obtener_nombre_rol(request.user) if request.user.is_authenticated else "CLIENTE"
    if desde_param == "dashboard" or (not desde_param and rol_actual in ("ADMINISTRADOR", "GERENTE")):
        url_volver = "/dashboard/"
        etiqueta_volver = "Volver al panel"
    elif desde_param == "recepcion" or (not desde_param and rol_actual == "RECEPCIONISTA"):
        url_volver = "/recepcion/"
        etiqueta_volver = "Volver a recepción"
    else:
        url_volver = "/"
        etiqueta_volver = "Seguir explorando"

    habitacion_preseleccionada = None
    if habitacion_param.isdigit():
        habitacion_preseleccionada = (
            Habitacion.objects.select_related("tipo")
            .filter(pk=int(habitacion_param))
            .first()
        )
        if habitacion_preseleccionada and not tipo_param:
            tipo_param = str(habitacion_preseleccionada.tipo_id)

    reservas_consultadas = []
    consulta_realizada = False
    if consulta_param:
        consulta_realizada = True
        codigo_limpio = consulta_param.lstrip("#").strip()
        filtro_consulta = Q(huesped__numero_documento__iexact=consulta_param)
        if codigo_limpio.isdigit():
            filtro_consulta = filtro_consulta | Q(pk=int(codigo_limpio))
        encontradas = (
            Reserva.objects.select_related("huesped", "habitacion", "habitacion__tipo")
            .prefetch_related("items_servicio__servicio", "pagos")
            .filter(filtro_consulta)
            .order_by("-id")[:10]
        )
        reservas_consultadas = _adjuntar_resumen_financiero(encontradas)

    contexto = {
        "tipos_habitacion": tipos_habitacion,
        "alojamiento": alojamiento,
        "entrada_inicial": entrada_inicial,
        "salida_inicial": salida_inicial,
        "habitacion_preseleccionada": habitacion_preseleccionada,
        "consulta_param": consulta_param,
        "consulta_realizada": consulta_realizada,
        "reservas_consultadas": reservas_consultadas,
        "desde_param": desde_param,
        "url_volver": url_volver,
        "etiqueta_volver": etiqueta_volver,
        "reserva_creada": None,
        "form_data": {
            "fecha_entrada": entrada_inicial,
            "fecha_salida": salida_inicial,
            "tipo_habitacion_id": tipo_param,
            "habitacion_preferida_id": str(habitacion_preseleccionada.pk) if habitacion_preseleccionada else "",
            "cantidad_huespedes": "1",
            "tipo_documento": "CC",
            "numero_documento": "",
            "nombres": "",
            "apellidos": "",
            "telefono": "",
            "correo": "",
            "nacionalidad": "Colombiana",
            "observaciones": "",
        },
    }

    if request.method == "POST":
        fecha_entrada_str = request.POST.get("fecha_entrada", "").strip()
        fecha_salida_str = request.POST.get("fecha_salida", "").strip()
        tipo_habitacion_id = request.POST.get("tipo_habitacion", "").strip()
        habitacion_preferida_str = request.POST.get("habitacion_preferida_id", "").strip()
        cantidad_huespedes_str = request.POST.get("cantidad_huespedes", "1").strip()

        tipo_documento = request.POST.get("tipo_documento", "CC").strip() or "CC"
        numero_documento = request.POST.get("numero_documento", "").strip()
        nombres = request.POST.get("nombres", "").strip()
        apellidos = request.POST.get("apellidos", "").strip()
        telefono = request.POST.get("telefono", "").strip()
        correo = request.POST.get("correo", "").strip()
        nacionalidad = request.POST.get("nacionalidad", "Colombiana").strip() or "Colombiana"
        observaciones = request.POST.get("observaciones", "").strip()

        contexto["form_data"] = {
            "fecha_entrada": fecha_entrada_str,
            "fecha_salida": fecha_salida_str,
            "tipo_habitacion_id": tipo_habitacion_id,
            "habitacion_preferida_id": habitacion_preferida_str,
            "cantidad_huespedes": cantidad_huespedes_str,
            "tipo_documento": tipo_documento,
            "numero_documento": numero_documento,
            "nombres": nombres,
            "apellidos": apellidos,
            "telefono": telefono,
            "correo": correo,
            "nacionalidad": nacionalidad,
            "observaciones": observaciones,
        }

        fecha_entrada = _parsear_fecha(fecha_entrada_str)
        fecha_salida = _parsear_fecha(fecha_salida_str)

        try:
            cantidad_huespedes = int(cantidad_huespedes_str)
        except ValueError:
            cantidad_huespedes = 0

        if not fecha_entrada or not fecha_salida:
            messages.error(request, "Debes ingresar una fecha de entrada y una fecha de salida válidas.")
            return render(request, "reserva.html", contexto)

        if fecha_salida <= fecha_entrada:
            messages.error(request, "La fecha de salida debe ser posterior a la fecha de entrada.")
            return render(request, "reserva.html", contexto)

        if cantidad_huespedes < 1:
            messages.error(request, "Debes indicar al menos 1 huésped.")
            return render(request, "reserva.html", contexto)

        if not all([numero_documento, nombres, apellidos, telefono, correo]):
            messages.error(request, "Completa todos los datos obligatorios del huésped.")
            return render(request, "reserva.html", contexto)

        tipo_obj = None
        precio_ref = None
        if tipo_habitacion_id.isdigit():
            tipo_obj = TipoHabitacion.objects.filter(pk=int(tipo_habitacion_id)).first()
        elif tipo_habitacion_id:
            try:
                precio_ref = Decimal(tipo_habitacion_id)
            except Exception:
                precio_ref = None

        hab_pref_id = None
        if habitacion_preferida_str.isdigit():
            hab_pref = Habitacion.objects.filter(pk=int(habitacion_preferida_str)).first()
            if hab_pref and (not tipo_obj or hab_pref.tipo_id == tipo_obj.pk):
                hab_pref_id = hab_pref.pk

        habitacion_asignada = _buscar_habitacion_disponible(
            fecha_entrada=fecha_entrada,
            fecha_salida=fecha_salida,
            cantidad_huespedes=cantidad_huespedes,
            tipo_id=tipo_obj.pk if tipo_obj else None,
            precio_ref=precio_ref,
            habitacion_preferida_id=hab_pref_id,
        )

        if not habitacion_asignada:
            messages.error(
                request,
                "No hay habitaciones disponibles para esa capacidad y rango de fechas. Intenta con otras fechas o tipo de habitación.",
            )
            return render(request, "reserva.html", contexto)

        noches = (fecha_salida - fecha_entrada).days
        valor_total = habitacion_asignada.tipo.precio_noche * Decimal(noches)

        try:
            with transaction.atomic():
                huesped, _ = Huesped.objects.update_or_create(
                    numero_documento=numero_documento,
                    defaults={
                        "tipo_documento": tipo_documento,
                        "nombres": nombres,
                        "apellidos": apellidos,
                        "telefono": telefono,
                        "correo": correo,
                        "nacionalidad": nacionalidad,
                        "informacion_contacto": observaciones,
                    },
                )

                nueva_reserva = Reserva(
                    huesped=huesped,
                    habitacion=habitacion_asignada,
                    fecha_entrada=fecha_entrada,
                    fecha_salida=fecha_salida,
                    cantidad_huespedes=cantidad_huespedes,
                    estado=Reserva.Estado.PENDIENTE,
                    valor_total=valor_total,
                )
                nueva_reserva.full_clean()
                nueva_reserva.save()

            contexto["reserva_creada"] = nueva_reserva
            messages.success(
                request,
                f"¡Reserva #{nueva_reserva.pk} registrada con éxito! Habitación asignada: {habitacion_asignada}.",
            )
        except ValidationError as exc:
            for error_msg in exc.messages:
                messages.error(request, error_msg)
        except Exception:
            messages.error(request, "Ocurrió un error al guardar la reserva en la base de datos.")

    return render(request, "reserva.html", contexto)