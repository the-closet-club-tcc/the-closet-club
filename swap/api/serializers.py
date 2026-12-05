from rest_framework import serializers
from closet.models import Clothing
from swap.models import SwapRequest


class SwapRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = SwapRequest
        fields = [
            'id',
            'sender',
            'recipient',
            'offered_item',
            'requested_item',
            'status',
            'created_at',
            'top_up_payer',
            'top_up_amount',
        ]
        read_only_fields = fields

class SwapItemSerializer(serializers.ModelSerializer):
    owner = serializers.CharField(source='owner.username', read_only=True)

    class Meta:
        model = Clothing
        fields = ['id', 'name', 'photo', 'size', 'condition', 'status', 'owner']
        read_only_fields = fields


class CreateSwapRequestSerializer(serializers.Serializer):
    requested_item = serializers.IntegerField(min_value=1)
