from django.contrib.auth import authenticate, login, logout
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from rest_framework import generics, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Review, User, Verification
from .serializers import ReviewSerializer, UserSerializer, VerificationSerializer


class RegisterAPIView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        username = (request.data.get("username") or "").strip()
        email = (request.data.get("email") or "").strip()
        password = request.data.get("password") or ""
        foto_profil = request.FILES.get("foto_profil")

        if not username or not email or not password:
            return Response(
                {"status": False, "message": "Username, email, and password are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if len(password) < 8:
            return Response(
                {"status": False, "message": "Password must be at least 8 characters."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            validate_email(email)
        except ValidationError:
            return Response(
                {"status": False, "message": "Please enter a valid email address."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if User.objects.filter(username=username).exists():
            return Response(
                {"status": False, "message": "Username is already taken."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if User.objects.filter(email=email).exists():
            return Response(
                {"status": False, "message": "Email is already registered."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = User.objects.create_user(
            username=username,
            email=email,
            password=password,
            foto_profil=foto_profil,
        )

        return Response(
            {
                "status": True,
                "success": True,
                "message": "Account created successfully.",
                "username": user.username,
            },
            status=status.HTTP_201_CREATED,
        )


class LoginAPIView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        username = (request.data.get("username") or "").strip()
        password = request.data.get("password") or ""

        if not username or not password:
            return Response(
                {"status": False, "message": "Username and password are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = authenticate(request, username=username, password=password)
        if user is None:
            return Response(
                {"status": False, "message": "Invalid username or password."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        login(request, user)
        waktu_login = timezone.localtime().strftime("%Y-%m-%d %H:%M:%S")

        response = Response(
            {
                "status": True,
                "message": "Login successful.",
                "username": user.username,
                "is_verified": user.is_verified,
            },
            status=status.HTTP_200_OK,
        )
        response.set_cookie(
            "last_login",
            waktu_login,
            httponly=True,
            samesite="Lax",
        )
        return response


@method_decorator(csrf_exempt, name="dispatch")
class LogoutAPIView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        logout(request)
        response = Response(
            {"status": True, "message": "Logged out successfully."},
            status=status.HTTP_200_OK,
        )
        response.delete_cookie("last_login")
        return response


class UserListAPIView(generics.ListAPIView):
    queryset = User.objects.all().order_by("username")
    serializer_class = UserSerializer
    permission_classes = [AllowAny]


class PublicProfileAPIView(generics.RetrieveAPIView):
    queryset = User.objects.all()
    serializer_class = UserSerializer
    lookup_field = "username"
    permission_classes = [AllowAny]


class CurrentUserProfileAPIView(generics.RetrieveUpdateAPIView):
    serializer_class = UserSerializer
    permission_classes = [IsAuthenticated]

    def get_object(self):
        return self.request.user


class UserReviewsAPIView(generics.ListAPIView):
    serializer_class = ReviewSerializer
    permission_classes = [AllowAny]

    def get_queryset(self):
        user = get_object_or_404(User, username=self.kwargs["username"])
        return Review.objects.filter(penerima_review=user).order_by("-tanggal")


class VerificationStatusAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        verification = Verification.objects.filter(user=request.user).first()
        if verification is None:
            return Response(
                {
                    "is_verified": request.user.is_verified,
                    "status": "not_submitted",
                }
            )
        serializer = VerificationSerializer(verification)
        return Response(serializer.data)