from datetime import timedelta
from django.utils import timezone
from rest_framework import serializers
from .models import Review, User, Verification


class ReviewSerializer(serializers.ModelSerializer):
    pemberi_username = serializers.CharField(source="pemberi_review.username", read_only=True)
    penerima_username = serializers.CharField(source="penerima_review.username", read_only=True)
    can_edit = serializers.SerializerMethodField()

    class Meta:
        model = Review
        fields = [
            "id",
            "pemberi_username",
            "penerima_username",
            "swap_request",
            "rating",
            "komentar",
            "tanggal",
            "can_edit",
        ]
        read_only_fields = [
            "id",
            "pemberi_username",
            "penerima_username",
            "swap_request",
            "tanggal",
            "can_edit",
        ]

    def get_can_edit(self, obj):
        request = self.context.get("request")
        if request is None or not request.user.is_authenticated:
            return False
        now = timezone.now()
        return (
            obj.pemberi_review_id == request.user.pk
            and obj.tanggal <= now <= obj.tanggal + timedelta(hours=24)
        )


class UserSerializer(serializers.ModelSerializer):
    average_rating = serializers.SerializerMethodField()
    reviews_given = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "first_name",
            "last_name",
            "email",
            "foto_profil",
            "is_verified",
            "bio",
            "lokasi",
            "average_rating",
            "reviews_given",
        ]
        read_only_fields = [
            "id",
            "username",
            "is_verified",
            "average_rating",
            "reviews_given",
        ]

    def get_fields(self):
        fields = super().get_fields()
        instance = getattr(self, "instance", None)
        if instance is not None and instance.is_verified:
            for name in ("first_name", "last_name", "email"):
                fields[name].read_only = True
        return fields

    def get_average_rating(self, obj):
        return obj.get_rata_rata_rating()

    def get_reviews_given(self, obj):
        qs = obj.reviews_given.select_related("penerima_review").order_by("-tanggal", "-pk")
        return ReviewSerializer(qs, many=True, context=self.context).data


class VerificationSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source="user.username", read_only=True)

    class Meta:
        model = Verification
        fields = ["id", "username", "status", "tanggal_pengajuan"]
        read_only_fields = ["id", "username", "status", "tanggal_pengajuan"]