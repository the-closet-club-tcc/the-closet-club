from rest_framework import serializers

from closet.forms import MAX_PHOTO_MB
from closet.locks import lock_reason
from closet.models import Clothing


class ClothingSerializer(serializers.ModelSerializer):
    """Representasi pakaian untuk dibaca klien (list, detail, katalog publik)."""

    owner = serializers.CharField(source='owner.username', read_only=True)
    photo = serializers.SerializerMethodField()
    size_display = serializers.CharField(source='get_size_display', read_only=True)
    condition_display = serializers.CharField(source='get_condition_display', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    # Alasan item terkunci (sedang di swap / sudah ditukar). String kosong = bebas.
    lock_reason = serializers.SerializerMethodField()

    class Meta:
        model = Clothing
        fields = [
            'id', 'name', 'photo', 'size', 'size_display',
            'condition', 'condition_display', 'description',
            'status', 'status_display', 'lock_reason', 'owner', 'created_at',
        ]

    def get_photo(self, obj):
        if not obj.photo:
            return None
        url = obj.photo.url
        request = self.context.get('request')
        if request and url.startswith('/'):
            return request.build_absolute_uri(url)  # lokal: /media/... jadi absolut
        return url  # Cloudinary sudah absolut

    def get_lock_reason(self, obj):
        # 'reserved' dihitung sekali oleh view supaya tidak query per item
        return lock_reason(obj, self.context.get('reserved'))


class ClothingWriteSerializer(serializers.ModelSerializer):
    """Input tambah / ubah pakaian (multipart: foto + field teks)."""

    class Meta:
        model = Clothing
        fields = ['photo', 'name', 'size', 'condition', 'description', 'status']
        extra_kwargs = {'photo': {'required': False}}

    def validate_photo(self, photo):
        if photo.size > MAX_PHOTO_MB * 1024 * 1024:
            raise serializers.ValidationError(f'Photo must be {MAX_PHOTO_MB} MB or smaller.')
        return photo

    def validate_status(self, value):
        already = self.instance is not None and self.instance.status == Clothing.Status.SWAPPED
        if value == Clothing.Status.SWAPPED and not already:
            raise serializers.ValidationError('"Already swapped" is set by the Swap module.')
        return value

    def validate(self, attrs):
        if self.instance is None:
            if 'photo' not in attrs:
                raise serializers.ValidationError({'photo': 'A photo is required.'})
            return attrs
        reason = lock_reason(self.instance, self.context.get('reserved'))
        if reason and attrs.get('status', self.instance.status) != self.instance.status:
            raise serializers.ValidationError(
                {'status': f'Availability is locked: {reason.lower()}.'}
            )
        return attrs
