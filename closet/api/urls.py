from django.urls import path

from . import views

urlpatterns = [
    path('items/', views.ClothingListAPI.as_view(), name='api_items'),
    path('items/<int:pk>/', views.ClothingDetailAPI.as_view(), name='api_item_detail'),
    path('users/<str:username>/items/', views.UserClosetAPI.as_view(), name='api_user_items'),
]