from django.urls import path

from swap.api.views import (
    CreateSwapRequestAPIView,
    SwapItemListAPIView,
    IncomingSwapRequestAPIView,
    OutgoingSwapRequestAPIView,
)

urlpatterns = [
    path('items/', SwapItemListAPIView.as_view(), name='api_swap_items'),
    path('requests/', CreateSwapRequestAPIView.as_view(), name='api_swap_request_create'),
    path(
        'requests/incoming/',
        IncomingSwapRequestAPIView.as_view(),
        name='api_swap_requests_incoming',
    ),
    path(
        'requests/outgoing/',
        OutgoingSwapRequestAPIView.as_view(),
        name='api_swap_requests_outgoing',
    ),
]