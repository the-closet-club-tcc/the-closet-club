from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404
from django.db.models import Q

from chat.models import Block

from chat.api.authentication import CsrfExemptSessionAuthentication
from swap.availability import available_swap_items
from swap.views import _apply_counter_offer, _send_request
from chat.services import users_blocked
from swap.api.serializers import (
    CounterOfferInputSerializer, CreateSwapRequestSerializer, SwapItemSerializer,
)


from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated

from .permissions import SwapBrowserOriginPermission
from swap.models import SwapRequest
from swap.api.serializers import SwapRequestSerializer


class IncomingSwapRequestAPIView(APIView):
    permission_classes = [IsAuthenticated, SwapBrowserOriginPermission]

    def get(self, request):
        swaps = SwapRequest.objects.filter(
            recipient=request.user
        ).select_related('sender', 'recipient', 'offered_item__owner', 'requested_item__owner')

        serializer = SwapRequestSerializer(swaps, many=True, context={'request': request})
        return Response(serializer.data)


class OutgoingSwapRequestAPIView(APIView):
    permission_classes = [IsAuthenticated, SwapBrowserOriginPermission]

    def get(self, request):
        swaps = SwapRequest.objects.filter(
            sender=request.user
        ).select_related('sender', 'recipient', 'offered_item__owner', 'requested_item__owner')

        serializer = SwapRequestSerializer(swaps, many=True, context={'request': request})
        return Response(serializer.data)


class SwapItemListAPIView(APIView):
    permission_classes = [IsAuthenticated, SwapBrowserOriginPermission]

    def get(self, request):
        blocked = Block.objects.filter(
            Q(blocker=request.user) | Q(blocked=request.user)
        )
        blocked_ids = set(blocked.values_list('blocker_id', flat=True))
        blocked_ids.update(blocked.values_list('blocked_id', flat=True))
        items = available_swap_items().exclude(owner=request.user).exclude(
            owner_id__in=blocked_ids,
        ).select_related('owner')
        return Response(SwapItemSerializer(
            items, many=True, context={'request': request},
        ).data)


class CreateSwapRequestAPIView(APIView):
    authentication_classes = [CsrfExemptSessionAuthentication]
    permission_classes = [IsAuthenticated, SwapBrowserOriginPermission]

    def post(self, request):
        serializer = CreateSwapRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            proposal, created = _send_request(
                request.user, serializer.validated_data['requested_item'],
            )
        except PermissionDenied as error:
            return Response({'detail': str(error)}, status=403)
        except ValueError as error:
            return Response({'detail': str(error)}, status=400)
        return Response({
            'created': created,
            'request': SwapRequestSerializer(proposal, context={'request': request}).data,
        }, status=201 if created else 200)


class CounterOfferAPIView(APIView):
    authentication_classes = [CsrfExemptSessionAuthentication]
    permission_classes = [IsAuthenticated, SwapBrowserOriginPermission]

    def _proposal(self, request, pk):
        proposal = get_object_or_404(
            SwapRequest.objects.select_related('sender', 'recipient', 'requested_item'),
            pk=pk, recipient=request.user,
        )
        if users_blocked(proposal.sender_id, proposal.recipient_id):
            raise PermissionDenied('Swaps are unavailable between blocked users.')
        return proposal

    def get(self, request, pk):
        proposal = self._proposal(request, pk)
        if proposal.status != SwapRequest.Status.PENDING:
            return Response({'detail': 'This request has already been updated.'}, status=409)
        item = proposal.requested_item
        if not item or item.owner_id != request.user.pk or not available_swap_items().filter(pk=item.pk).exists():
            return Response({'detail': 'Your requested piece is no longer available for swap.'}, status=400)
        items = available_swap_items().filter(owner=proposal.sender).select_related('owner')
        context = {'request': request}
        return Response({
            'items': SwapItemSerializer(items, many=True, context=context).data,
            'requested_item': SwapItemSerializer(item, context=context).data,
            'sender_username': proposal.sender.username,
            'recipient_username': proposal.recipient.username,
        })

    def post(self, request, pk):
        proposal = self._proposal(request, pk)
        if proposal.status != SwapRequest.Status.PENDING:
            return Response({'detail': 'This request has already been updated.'}, status=409)
        serializer = CounterOfferInputSerializer(
            data=request.data, context={'proposal': proposal},
        )
        if not serializer.is_valid():
            return Response({
                'detail': ' '.join(str(message) for errors in serializer.errors.values() for message in errors),
                'errors': serializer.errors,
            }, status=400)
        try:
            proposal = _apply_counter_offer(proposal, request.user, serializer.validated_data)
        except ValueError as error:
            return Response({'detail': str(error)}, status=409)
        except ValidationError as error:
            return Response({'detail': ' '.join(error.messages), 'errors': error.message_dict}, status=400)
        return Response(SwapRequestSerializer(proposal, context={'request': request}).data)
