from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import path
from gestion import views

FRONTEND_DIR = settings.BASE_DIR.parent / "frontend"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", views.index, name="index"),
    path("index.html", views.index),
    path("login/", views.login_view, name="login"),
    path("login.html", views.login_view),
    path("logout/", views.logout_view, name="logout"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("dashboard.html", views.dashboard),
    path("recepcion/", views.recepcion, name="recepcion"),
    path("recepcion.html", views.recepcion),
    path("reserva/", views.reserva, name="reserva"),
    path("reserva.html", views.reserva),
]

if settings.DEBUG:
    urlpatterns += static("/css/", document_root=FRONTEND_DIR / "css")
    urlpatterns += static("/vendor/", document_root=FRONTEND_DIR / "vendor")
    urlpatterns += static("/img/", document_root=FRONTEND_DIR / "css" / "img")