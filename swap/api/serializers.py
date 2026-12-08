from rest_framework import serializers
from closet.models import Clothing
from swap.models import SwapRequest


class SwapItemSerializer(serializers.ModelSerializer):
    owner = serializers.CharField(source='owner.username', read_only=True)

    class Meta:
        model = Clothing
        fields = ['id', 'name', 'photo', 'size', 'condition', 'status', 'owner']
        read_only_fields = fields


class SwapRequestSerializer(serializers.ModelSerializer):
    top_up_summary = serializers.CharField(read_only=True)
    sender_username = serializers.CharField(source='sender.username', read_only=True)
    recipient_username = serializers.CharField(source='recipient.username', read_only=True)
    offered_item_detail = SwapItemSerializer(source='offered_item', read_only=True, allow_null=True)
    requested_item_detail = SwapItemSerializer(source='requested_item', read_only=True, allow_null=True)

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
            'top_up_summary',
            'sender_username',
            'recipient_username',
            'offered_item_detail',
            'requested_item_detail',
        ]
        read_only_fields = fields


class CreateSwapRequestSerializer(serializers.Serializer):
    requested_item = serializers.IntegerField(min_value=1)
