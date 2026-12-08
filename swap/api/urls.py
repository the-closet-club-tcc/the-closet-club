from django.urls import path
from .mobile_views import (
    SwapActionAPIView, SwapReviewAPIView,
    SwapInterestListAPIView, SwapInterestRemoveAPIView,
)

from swap.api.views import (
    CounterOfferAPIView,
    CreateSwapRequestAPIView,
    SwapItemListAPIView,
    IncomingSwapRequestAPIView,
    OutgoingSwapRequestAPIView,
)

urlpatterns = [
    path('interests/', SwapInterestListAPIView.as_view(), name='api_swap_interests'),
    path('interests/<int:pk>/remove/', SwapInterestRemoveAPIView.as_view(), name='api_swap_interest_remove'),
    path('requests/<int:pk>/review/', SwapReviewAPIView.as_view(), name='api_swap_review'),
    path('requests/<int:pk>/actions/<str:action>/', SwapActionAPIView.as_view(), name='api_swap_action'),
    path('requests/<int:pk>/counter/', CounterOfferAPIView.as_view(), name='api_swap_counter_offer'),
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