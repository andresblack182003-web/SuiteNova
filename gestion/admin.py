from django.contrib import admin
from .models import (
    Alojamiento,
    Habitacion,
    Huesped,
    Pago,
    PerfilUsuario,
    Reserva,
    Rol,
    Servicio,
    ServicioReserva,
    TipoHabitacion,
)

admin.site.register(Rol)
admin.site.register(PerfilUsuario)
admin.site.register(Alojamiento)
admin.site.register(TipoHabitacion)
admin.site.register(Habitacion)
admin.site.register(Huesped)
admin.site.register(Servicio)
admin.site.register(Reserva)
admin.site.register(ServicioReserva)
admin.site.register(Pago)