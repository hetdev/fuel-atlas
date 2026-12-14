from django.urls import path

from . import views

app_name = "planner"
urlpatterns = [
    path("", views.map_view),
    path("map/", views.map_view, name="map"),
    path("map/states.geojson", views.state_boundaries, name="state-boundaries"),
    path("api/route/", views.RouteView.as_view(), name="route"),
    path("api/places/", views.PlaceSearchView.as_view(), name="places"),
]
