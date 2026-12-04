from django.urls import path

from .views import explorer, route_api

urlpatterns = [
    path("", explorer, name="explorer"),
    path("api/v1/routes/", route_api, name="route-api"),
]
