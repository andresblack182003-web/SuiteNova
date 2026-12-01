from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class Rol(models.Model):
    nombre = models.CharField(max_length=50, unique=True)
    descripcion = models.TextField(blank=True)

    def __str__(self):
        return self.nombre


class PerfilUsuario(models.Model):
    usuario = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    rol = models.ForeignKey(Rol, on_delete=models.PROTECT, related_name="usuarios")
    telefono = models.CharField(max_length=30, blank=True)

    def __str__(self):
        return f"{self.usuario.username} ({self.rol.nombre})"


class Alojamiento(models.Model):
    nombre = models.CharField(max_length=120)
    descripcion = models.TextField(blank=True)
    direccion = models.CharField(max_length=200)
    municipio = models.CharField(max_length=100)
    telefono = models.CharField(max_length=30, blank=True)
    correo = models.EmailField(blank=True)
    fotografia = models.ImageField(upload_to="alojamientos/", blank=True, null=True)

    def __str__(self):
        return f"{self.nombre} - {self.municipio}"


class TipoHabitacion(models.Model):
    nombre = models.CharField(max_length=80)
    descripcion = models.TextField(blank=True)
    capacidad_maxima = models.PositiveIntegerField(default=2)
    precio_noche = models.DecimalField(max_digits=10, decimal_places=2)

    def __str__(self):
        return self.nombre


class Habitacion(models.Model):
    class Estado(models.TextChoices):
        DISPONIBLE = "DISPONIBLE", "Disponible"
        OCUPADA = "OCUPADA", "Ocupada"
        LIMPIEZA = "LIMPIEZA", "Limpieza"
        MANTENIMIENTO = "MANTENIMIENTO", "Mantenimiento"

    alojamiento = models.ForeignKey(Alojamiento, on_delete=models.CASCADE, related_name="habitaciones")
    tipo = models.ForeignKey(TipoHabitacion, on_delete=models.PROTECT, related_name="habitaciones")
    numero = models.CharField(max_length=20)
    piso = models.CharField(max_length=20, blank=True)
    estado = models.CharField(max_length=20, choices=Estado.choices, default=Estado.DISPONIBLE)

    class Meta:
        unique_together = ("alojamiento", "numero")

    def __str__(self):
        return f"Hab. {self.numero} ({self.alojamiento.nombre})"


class Huesped(models.Model):
    tipo_documento = models.CharField(max_length=20)
    numero_documento = models.CharField(max_length=30, unique=True)
    nombres = models.CharField(max_length=100)
    apellidos = models.CharField(max_length=100)
    telefono = models.CharField(max_length=30)
    correo = models.EmailField()
    nacionalidad = models.CharField(max_length=60, default="Colombiana")
    informacion_contacto = models.CharField(max_length=200, blank=True)

    def __str__(self):
        return f"{self.nombres} {self.apellidos} ({self.numero_documento})"


class Servicio(models.Model):
    alojamiento = models.ForeignKey(Alojamiento, on_delete=models.CASCADE, related_name="servicios")
    nombre = models.CharField(max_length=100)
    descripcion = models.TextField(blank=True)
    precio = models.DecimalField(max_digits=10, decimal_places=2)

    def __str__(self):
        return f"{self.nombre} (${self.precio})"


class Reserva(models.Model):
    class Estado(models.TextChoices):
        PENDIENTE = "PENDIENTE", "Pendiente"
        CONFIRMADA = "CONFIRMADA", "Confirmada"
        CHECK_IN = "CHECK_IN", "Check-in"
        CHECK_OUT = "CHECK_OUT", "Check-out"
        CANCELADA = "CANCELADA", "Cancelada"

    huesped = models.ForeignKey(Huesped, on_delete=models.PROTECT, related_name="reservas")
    habitacion = models.ForeignKey(Habitacion, on_delete=models.PROTECT, related_name="reservas")
    servicios_adicionales = models.ManyToManyField(Servicio, through="ServicioReserva", blank=True)
    fecha_entrada = models.DateField()
    fecha_salida = models.DateField()
    cantidad_huespedes = models.PositiveIntegerField(default=1)
    estado = models.CharField(max_length=20, choices=Estado.choices, default=Estado.PENDIENTE)
    valor_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    def clean(self):
        if self.fecha_entrada and self.fecha_salida and self.fecha_salida <= self.fecha_entrada:
            raise ValidationError("La fecha de salida debe ser posterior a la fecha de entrada.")

        if self.habitacion_id and self.cantidad_huespedes > self.habitacion.tipo.capacidad_maxima:
            raise ValidationError("El número de huéspedes supera la capacidad máxima de la habitación.")

        if self.habitacion_id and self.fecha_entrada and self.fecha_salida and self.estado != self.Estado.CANCELADA:
            cruce = Reserva.objects.filter(
                habitacion=self.habitacion,
                fecha_entrada__lt=self.fecha_salida,
                fecha_salida__gt=self.fecha_entrada,
            ).exclude(pk=self.pk).exclude(estado=self.Estado.CANCELADA)
            if cruce.exists():
                raise ValidationError("La habitación ya tiene una reserva activa en ese rango de fechas.")

    def __str__(self):
        return f"Reserva #{self.pk or 'Nueva'} - {self.huesped}"


class ServicioReserva(models.Model):
    reserva = models.ForeignKey(Reserva, on_delete=models.CASCADE, related_name="items_servicio")
    servicio = models.ForeignKey(Servicio, on_delete=models.PROTECT)
    cantidad = models.PositiveIntegerField(default=1)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    def save(self, *args, **kwargs):
        self.subtotal = self.servicio.precio * self.cantidad
        super().save(*args, **kwargs)


class Pago(models.Model):
    class Metodo(models.TextChoices):
        EFECTIVO = "EFECTIVO", "Efectivo"
        TARJETA = "TARJETA", "Tarjeta"
        TRANSFERENCIA = "TRANSFERENCIA", "Transferencia"

    reserva = models.ForeignKey(Reserva, on_delete=models.CASCADE, related_name="pagos")
    monto = models.DecimalField(max_digits=12, decimal_places=2)
    metodo_pago = models.CharField(max_length=20, choices=Metodo.choices, default=Metodo.EFECTIVO)
    fecha_pago = models.DateTimeField(auto_now_add=True)
    observacion = models.CharField(max_length=200, blank=True)

    def __str__(self):
        return f"Pago ${self.monto} - Reserva #{self.reserva.pk}"