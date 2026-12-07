from django.contrib.auth import get_user_model
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from closet.locks import lock_reason, reserved_ids
from closet.models import Clothing, delete_stored_file
from closet.views import _apply_filters

from .authentication import CsrfExemptSessionAuthentication
from .serializers import ClothingSerializer, ClothingWriteSerializer


class ClosetAPIView(APIView):
    authentication_classes = [CsrfExemptSessionAuthentication]
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def read_context(self, request, **extra):
        return {'request': request, 'reserved': reserved_ids(), **extra}


class ClothingListAPI(ClosetAPIView):
    """GET: pakaian milik user login (terbaru dulu; filter q/size/condition/status).
    POST: tambah pakaian baru (multipart, foto wajib)."""

    def get(self, request):
        items = request.user.clothes.order_by('-created_at', '-id')
        items = _apply_filters(items, request.query_params, allow_status=True)
        data = ClothingSerializer(items, many=True, context=self.read_context(request)).data
        return Response(data)

    def post(self, request):
        ser = ClothingWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        item = ser.save(owner=request.user)
        data = ClothingSerializer(item, context=self.read_context(request)).data
        return Response(data, status=status.HTTP_201_CREATED)


class ClothingDetailAPI(ClosetAPIView):
    """GET detail, PATCH ubah (foto opsional), DELETE hapus. Milik orang lain -> 404."""

    def get_item(self, request, pk):
        return get_object_or_404(request.user.clothes, pk=pk)

    def get(self, request, pk):
        item = self.get_item(request, pk)
        return Response(ClothingSerializer(item, context=self.read_context(request)).data)

    def patch(self, request, pk):
        item = self.get_item(request, pk)
        old_photo = item.photo.name if item.photo else None
        ser = ClothingWriteSerializer(
            item, data=request.data, partial=True,
            context={'reserved': reserved_ids()},
        )
        ser.is_valid(raise_exception=True)
        item = ser.save()
        if old_photo and old_photo != item.photo.name:
            delete_stored_file(item.photo.storage, old_photo)  # foto lama dibuang
        return Response(ClothingSerializer(item, context=self.read_context(request)).data)

    def delete(self, request, pk):
        item = self.get_item(request, pk)
        reason = lock_reason(item)
        if reason:
            return Response(
                {'detail': f"Can't be deleted: {reason.lower()}."},
                status=status.HTTP_409_CONFLICT,
            )
        item.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class UserClosetAPI(ClosetAPIView):
    """Katalog publik: pakaian yang sedang ditawarkan milik user lain (untuk View Closet)."""

    permission_classes = [AllowAny]

    def get(self, request, username):
        owner = get_object_or_404(get_user_model(), username=username)
        items = _apply_filters(owner.clothes.offered(), request.query_params)
        items = items.order_by('-created_at', '-id')
        data = ClothingSerializer(items, many=True, context=self.read_context(request)).data
        return Response(data)
