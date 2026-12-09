from django.contrib import messages
from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from chat.api.authentication import CsrfExemptSessionAuthentication
from chat.models import Block
from swap.models import Interest, SwapRequest
from swap.availability import ACTIVE_STATUSES, available_swap_items
from swap.views import review_swap, update_request_status
from .permissions import SwapBrowserOriginPermission
from .serializers import (
    SwapItemSerializer, SwapRequestSerializer, SwapReviewInputSerializer,
)


class SwapMobileAPIView(APIView):
    authentication_classes = [CsrfExemptSessionAuthentication]
    permission_classes = [IsAuthenticated, SwapBrowserOriginPermission]

    def proposal(self, request, pk):
        return get_object_or_404(
            SwapRequest.objects.filter(Q(sender=request.user) | Q(recipient=request.user)),
            pk=pk,
        )

    def result(self, request, proposal, response, previous_notice_count):
        notices = list(messages.get_messages(request._request))[previous_notice_count:]
        notice = ' '.join(str(message) for message in notices)
        if response.status_code >= 400:
            return Response({'detail': 'This action could not be completed.'}, status=response.status_code)
        if any(message.level >= messages.ERROR for message in notices):
            return Response({'detail': notice}, status=409)
        proposal.refresh_from_db()
        return Response({
            'notice': notice,
            'request': SwapRequestSerializer(proposal, context={'request': request}).data,
        })


class SwapActionAPIView(SwapMobileAPIView):
    def post(self, request, pk, action):
        if action not in ('accept', 'decline', 'cancel', 'start', 'complete', 'keep'):
            return Response({'detail': 'Unknown swap action.'}, status=400)
        proposal = self.proposal(request, pk)
        previous_notice_count = len(list(messages.get_messages(request._request)))
        response = update_request_status(request._request, pk, action)
        return self.result(request, proposal, response, previous_notice_count)


class SwapReviewAPIView(SwapMobileAPIView):
    def post(self, request, pk):
        proposal = self.proposal(request, pk)
        if proposal.status != SwapRequest.Status.COMPLETED:
            return Response({'detail': 'Complete the swap before leaving a review.'}, status=403)
        serializer = SwapReviewInputSerializer(data=request.data)
        if not serializer.is_valid():
            return Response({
                'detail': ' '.join(str(message) for errors in serializer.errors.values() for message in errors),
                'errors': serializer.errors,
            }, status=400)
        raw_request = request._request
        original_post = raw_request.POST
        previous_notice_count = len(list(messages.get_messages(raw_request)))
        try:
            raw_request.POST = serializer.validated_data
            response = review_swap(raw_request, pk)
        finally:
            raw_request.POST = original_post
        return self.result(request, proposal, response, previous_notice_count)


class SwapInterestListAPIView(SwapMobileAPIView):
    def get(self, request):
        blocked = Block.objects.filter(Q(blocker=request.user) | Q(blocked=request.user))
        blocked_ids = set(blocked.values_list('blocker_id', flat=True))
        blocked_ids.update(blocked.values_list('blocked_id', flat=True))
        interests = Interest.objects.filter(user=request.user).exclude(
            item__owner_id__in=blocked_ids,
        ).select_related('item__owner')
        available_ids = set(available_swap_items().exclude(owner=request.user).values_list('pk', flat=True))
        active_requests = {
            proposal.requested_item_id: proposal
            for proposal in SwapRequest.objects.filter(sender=request.user, status__in=ACTIVE_STATUSES)
        }
        entries = []
        for interest in interests:
            active = active_requests.get(interest.item_id)
            entries.append({
                'id': interest.pk,
                'item': SwapItemSerializer(interest.item, context={'request': request}).data,
                'available': interest.item_id in available_ids,
                'active_request_id': active.pk if active else None,
                'active_request_status': active.status if active else None,
            })
        return Response(entries)


class SwapInterestRemoveAPIView(SwapMobileAPIView):
    def post(self, request, pk):
        interest = get_object_or_404(Interest, pk=pk, user=request.user)
        interest.delete()
        return Response({'removed': True})