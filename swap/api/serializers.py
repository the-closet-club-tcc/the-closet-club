from rest_framework import serializers
from closet.models import Clothing
from swap.models import SwapRequest
from swap.forms import CounterOfferForm
from accounts.forms import ReviewForm


class SwapItemSerializer(serializers.ModelSerializer):
    owner = serializers.CharField(source='owner.username', read_only=True)

    class Meta:
        model = Clothing
        fields = ['id', 'name', 'photo', 'size', 'condition', 'description', 'status', 'owner']
        read_only_fields = fields


class SwapRequestSerializer(serializers.ModelSerializer):
    has_reviewed = serializers.SerializerMethodField()

    def get_has_reviewed(self, proposal):
        request = self.context.get('request')
        if request is None:
            return False
        return (proposal.review_links.filter(reviewer=request.user).exists()
                or proposal.reviews.filter(pemberi_review=request.user).exists())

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
            'cancellation_requested_by',
            'sender_confirmed_at',
            'recipient_confirmed_at',
            'has_reviewed',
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


class CounterOfferInputSerializer(serializers.Serializer):
    offered_item = serializers.IntegerField(min_value=1)
    top_up_payer = serializers.ChoiceField(
        choices=SwapRequest.TopUpPayer.choices,
        required=False, allow_blank=True, default=SwapRequest.TopUpPayer.NONE,
    )
    top_up_amount = serializers.DecimalField(
        max_digits=12, decimal_places=0, min_value=1,
        required=False, allow_null=True,
    )

    def validate(self, attrs):
        # Reuse the website's availability, ownership, and top-up rules.
        form = CounterOfferForm(attrs, proposal=self.context['proposal'])
        if not form.is_valid():
            raise serializers.ValidationError(form.errors)
        return form.cleaned_data


class SwapReviewInputSerializer(serializers.Serializer):
    rating = serializers.ChoiceField(choices=[str(value) for value in range(1, 6)])
    komentar = serializers.CharField(required=False, allow_blank=True, allow_null=True)

    def validate(self, attrs):
        form = ReviewForm(attrs)
        if not form.is_valid():
            raise serializers.ValidationError(form.errors)
        return form.cleaned_data
