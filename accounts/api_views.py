import base64
from datetime import timedelta
from django.contrib.auth import authenticate, login, logout
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.validators import validate_email
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from rest_framework import generics, status
from rest_framework.authentication import BasicAuthentication, SessionAuthentication
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Review, User, Verification
from .serializers import ReviewSerializer, UserSerializer, VerificationSerializer

class CsrfExemptSessionAuthentication(SessionAuthentication):
    def enforce_csrf(self, request):
        return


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
    authentication_classes = []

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
    authentication_classes = [CsrfExemptSessionAuthentication]
    permission_classes = [IsAuthenticated]

    def get_object(self):
        return self.request.user

    def post(self, request, *args, **kwargs):
        foto_b64 = request.data.get("foto_profil_base64")
        if foto_b64:
            if ";base64," in foto_b64:
                foto_b64 = foto_b64.split(";base64,", 1)[1]
            filename = (request.data.get("foto_profil_name") or "profile.jpg").strip() or "profile.jpg"
            decoded_file = base64.b64decode(foto_b64)
            user = self.get_object()
            user.foto_profil.save(filename, ContentFile(decoded_file), save=True)

            data = {
                k: v
                for k, v in request.data.items()
                if k not in ("foto_profil_base64", "foto_profil_name")
            }
            serializer = self.get_serializer(user, data=data, partial=True)
            serializer.is_valid(raise_exception=True)
            self.perform_update(serializer)
            return Response(serializer.data)

        return self.partial_update(request, *args, **kwargs)


class UserReviewsAPIView(generics.ListAPIView):
    serializer_class = ReviewSerializer
    permission_classes = [AllowAny]

    def get_queryset(self):
        user = get_object_or_404(User, username=self.kwargs["username"])
        return Review.objects.filter(penerima_review=user).order_by("-tanggal")


class VerificationStatusAPIView(APIView):
    authentication_classes = [CsrfExemptSessionAuthentication]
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

    @transaction.atomic
    def post(self, request):
        user = User.objects.select_for_update().get(pk=request.user.pk)
        if user.is_verified:
            return Response(
                {"status": False, "message": "Your account is already verified."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            user.validate_verification_details()
        except ValidationError as err:
            if hasattr(err, "message_dict"):
                first_msg = next(iter(err.message_dict.values()))[0]
            else:
                first_msg = err.messages[0]
            return Response(
                {"status": False, "message": first_msg},
                status=status.HTTP_400_BAD_REQUEST,
            )

        verification = Verification.objects.select_for_update().filter(user=user).first()
        if verification is None:
            verification = Verification.objects.create(user=user, status="pending")
            data = VerificationSerializer(verification).data
            data["message"] = "Verification request submitted."
            return Response(data, status=status.HTTP_201_CREATED)

        if verification.status == "pending":
            return Response(
                {"status": False, "message": "Your verification request is already pending review."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        verification.status = "pending"
        verification.save()
        data = VerificationSerializer(verification).data
        data["message"] = "Verification request re-submitted."
        return Response(data, status=status.HTTP_200_OK)


class DeleteAccountAPIView(APIView):
    authentication_classes = [CsrfExemptSessionAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        username = (request.data.get("username") or "").strip()
        password = request.data.get("password") or ""

        if username != request.user.username or not request.user.check_password(password):
            return Response(
                {"status": False, "message": "Username or password does not match your account."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = request.user
        logout(request)
        user.delete()
        response = Response(
            {"status": True, "message": "Your account has been permanently deleted."},
            status=status.HTTP_200_OK,
        )
        response.delete_cookie("last_login")
        return response





@method_decorator(csrf_exempt, name="dispatch")
class EditReviewAPIView(APIView):
    authentication_classes = [CsrfExemptSessionAuthentication, BasicAuthentication]
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request, review_id):
        try:
            review = get_object_or_404(
                Review.objects.select_for_update(),
                pk=review_id,
                pemberi_review=request.user,
            )

            now = timezone.now()
            if now < review.tanggal or now > review.tanggal + timedelta(hours=24):
                return Response(
                    {
                        "status": False,
                        "message": "Reviews can only be edited within 24 hours of submission.",
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            serializer = ReviewSerializer(
                review,
                data=request.data,
                partial=True,
                context={"request": request},
            )
            if not serializer.is_valid():
                return Response(
                    {
                        "status": False,
                        "message": f"Invalid data: {serializer.errors}",
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            serializer.save()
            data = serializer.data
            data["status"] = True
            data["message"] = "Your review has been updated."
            return Response(data, status=status.HTTP_200_OK)
        except Exception as e:
            return Response(
                {"status": False, "message": f"Server error: {str(e)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )