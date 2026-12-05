from django.core.exceptions import PermissionDenied
from django.db.models import Q

from chat.models import Block

from chat.api.authentication import CsrfExemptSessionAuthentication
from swap.availability import available_swap_items
from swap.views import _send_request
from swap.api.serializers import CreateSwapRequestSerializer, SwapItemSerializer


from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated

from swap.models import SwapRequest
from swap.api.serializers import SwapRequestSerializer


class IncomingSwapRequestAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        swaps = SwapRequest.objects.filter(
            recipient=request.user
        )

        serializer = SwapRequestSerializer(swaps, many=True)
        return Response(serializer.data)


class OutgoingSwapRequestAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        swaps = SwapRequest.objects.filter(
            sender=request.user
        )

        serializer = SwapRequestSerializer(swaps, many=True)
        return Response(serializer.data)


class SwapItemListAPIView(APIView):
    permission_classes = [IsAuthenticated]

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
    permission_classes = [IsAuthenticated]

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
            'request': SwapRequestSerializer(proposal).data,
        }, status=201 if created else 200)
