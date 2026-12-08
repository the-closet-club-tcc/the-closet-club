from django.urls import path
from . import api_views

urlpatterns = [
    path("auth/register/", api_views.RegisterAPIView.as_view(), name="api_register"),
    path("auth/login/", api_views.LoginAPIView.as_view(), name="api_login"),
    path("auth/logout/", api_views.LogoutAPIView.as_view(), name="api_logout"),
    path("users/", api_views.UserListAPIView.as_view(), name="api_user_list"),
    path("profile/", api_views.CurrentUserProfileAPIView.as_view(), name="api_current_profile"),
    path("users/<str:username>/", api_views.PublicProfileAPIView.as_view(), name="api_public_profile"),
    path("users/<str:username>/reviews/", api_views.UserReviewsAPIView.as_view(), name="api_user_reviews"),
    path("verification/", api_views.VerificationStatusAPIView.as_view(), name="api_verification_status"),
    path("delete/", api_views.DeleteAccountAPIView.as_view(), name="api_delete_account"),
    path("reviews/<int:review_id>/edit/", api_views.EditReviewAPIView.as_view(), name="api_edit_review"),
]