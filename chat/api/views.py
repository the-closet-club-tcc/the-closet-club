from decimal import Decimal, InvalidOperation
import mimetypes
import os

from django.contrib.auth import get_user_model
from django.contrib import messages as dj_messages
from django.core.exceptions import SuspiciousFileOperation
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.text import get_valid_filename
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from chat.forms import ReportForm
from chat.models import Attachment, Block, Conversation, Message
from chat.osm import search_places
from chat.services import sync_swap_cards, sync_swap_conversations
from chat.views import (
    DOC_EXTS, IMAGE_EXTS, MAX_UPLOAD,
    _blocked_state, _conversation_items, _get_conversation,
    _mark_sent, _normalize_image, _recent_messages, _send_denied, swap_action as web_swap_action
)
from .authentication import CsrfExemptSessionAuthentication
from .serializers import (
    ConversationItemSerializer, MessageSerializer, UserMiniSerializer, profile_summary,
)

class ChatAPIView(APIView):
    authentication_classes = [CsrfExemptSessionAuthentication]
    permission_classes = [IsAuthenticated]


class ConversationListAPI(ChatAPIView):
    def get(self, request):
        sync_swap_conversations(request.user)
        items = _conversation_items(request.user)
        data = ConversationItemSerializer(items, many=True, context={'request': request}).data
        return Response(data)


class MessageListCreateAPI(ChatAPIView):
    def get(self, request, conversation_id):
        conv = _get_conversation(request.user, conversation_id)  # non-peserta -> 404
        sync_swap_cards(conv)
        conv.messages.filter(is_read=False).exclude(sender=request.user).update(is_read=True)
        other = conv.other_user(request.user)
        blocked_by_me, blocked_me = _blocked_state(request.user, other)
        msgs = _recent_messages(conv, request.user)
        return Response({
            'conversation': {
                'id': conv.id,
                'other': profile_summary(other, request),
                'other_username': other.username,
                'item_id': conv.item_id,
                'item_name': conv.item_name,
                'accepted': conv.accepted,
                'is_request': (not conv.accepted) and request.user.pk == conv.user2_id,
                'blocked_by_me': blocked_by_me,
                'blocked_me': blocked_me,
                'me_id': request.user.pk,                
            },
            'messages': MessageSerializer(msgs, many=True, context={'request': request}).data,
        })

    def post(self, request, conversation_id):
        conv = _get_conversation(request.user, conversation_id)
        denied = _send_denied(request.user, conv)
        if denied:
            return Response({'detail': denied.content.decode()}, status=denied.status_code)

        content = str(request.data.get('content', '')).strip()[:2000]
        if not content:
            return Response({'detail': 'Message cannot be empty.'}, status=400)

        reply_to = None
        raw = str(request.data.get('reply_to') or '')
        if raw.isdigit():
            reply_to = conv.visible_messages(request.user).filter(pk=int(raw)).first()

        msg = Message.objects.create(
            conversation=conv, sender=request.user, content=content,
            reply_to=reply_to, has_reply=reply_to is not None,
        )
        _mark_sent(conv, request.user)
        return Response(MessageSerializer(msg, context={'request': request}).data, status=201)

class StartConversationAPI(ChatAPIView):
    def post(self, request):
        raw = str(request.data.get('user_id', ''))
        if not raw.isdigit():
            return Response({'detail': 'A valid user_id is required.'}, status=400)
        other = get_object_or_404(get_user_model(), pk=int(raw))
        if other == request.user:
            return Response({'detail': 'You cannot message yourself.'}, status=400)
        if any(_blocked_state(request.user, other)):
            return Response({'detail': 'Cannot start conversation with this user.'}, status=403)

        conv = Conversation.objects.filter(
            Q(user1=request.user, user2=other) | Q(user1=other, user2=request.user)
        ).first()
        if conv is None:
            conv = Conversation.objects.create(user1=request.user, user2=other, accepted=False)

        item_id = str(request.data.get('item_id', ''))
        if item_id.isdigit():
            conv.item_id = int(item_id)
            conv.item_name = str(request.data.get('item_name', ''))[:150]
            conv.save()
        return Response({'id': conv.id, 'username': other.username})


class UserSearchAPI(ChatAPIView):
    def get(self, request):
        q = request.query_params.get('q', '').strip()[:50]
        blocked_ids = set(
            Block.objects.filter(blocker=request.user).values_list('blocked_id', flat=True)
        ) | set(
            Block.objects.filter(blocked=request.user).values_list('blocker_id', flat=True)
        )
        qs = get_user_model().objects.exclude(pk=request.user.pk).exclude(pk__in=blocked_ids)
        if q:
            qs = qs.filter(username__icontains=q)
        users = qs.order_by('username')[:20]
        return Response(UserMiniSerializer(users, many=True, context={'request': request}).data)

class MessageEditAPI(ChatAPIView):
    def post(self, request, message_id):
        msg = get_object_or_404(
            Message, pk=message_id, sender=request.user, message_type='text',
        )
        _get_conversation(request.user, msg.conversation_id)
        content = str(request.data.get('content', '')).strip()[:2000]
        if not content:
            return Response({'detail': 'Message cannot be empty.'}, status=400)
        if content != msg.content:
            msg.content = content
            msg.is_edited = True
            msg.save()
        return Response(MessageSerializer(msg, context={'request': request}).data)


class MessageDeleteAPI(ChatAPIView):
    def post(self, request, message_id):
        msg = get_object_or_404(
            Message.objects.exclude(message_type='swap'),
            pk=message_id, sender=request.user,
        )
        _get_conversation(request.user, msg.conversation_id)
        msg.delete()
        return Response({'status': 'ok'})    

class AcceptConversationAPI(ChatAPIView):
    def post(self, request, conversation_id):
        conv = _get_conversation(request.user, conversation_id)
        if request.user.pk == conv.user2_id and not conv.accepted:
            conv.accepted = True
            conv.save(update_fields=['accepted'])
        return Response({'status': 'ok'})


class DeleteConversationAPI(ChatAPIView):
    def post(self, request, conversation_id):
        conv = _get_conversation(request.user, conversation_id)
        now = timezone.now()
        if request.user.pk == conv.user1_id:
            conv.cleared_at_user1 = now
            conv.save(update_fields=['cleared_at_user1'])
        else:
            conv.cleared_at_user2 = now
            conv.save(update_fields=['cleared_at_user2'])
        return Response({'status': 'ok'})


class BlockAPI(ChatAPIView):
    def post(self, request, conversation_id):
        conv = _get_conversation(request.user, conversation_id)
        Block.objects.get_or_create(blocker=request.user, blocked=conv.other_user(request.user))
        return Response({'status': 'ok'})


class UnblockAPI(ChatAPIView):
    def post(self, request, conversation_id):
        conv = _get_conversation(request.user, conversation_id)
        Block.objects.filter(
            blocker=request.user, blocked=conv.other_user(request.user),
        ).delete()
        return Response({'status': 'ok'})


class ReportAPI(ChatAPIView):
    def post(self, request, conversation_id):
        conv = _get_conversation(request.user, conversation_id)
        other = conv.other_user(request.user)
        form = ReportForm(request.data)
        if not form.is_valid():
            text = ' '.join(e for errs in form.errors.values() for e in errs)
            return Response({'detail': text or 'Invalid report.'}, status=400)

        target = None
        raw = str(request.data.get('message_id') or '')
        if raw:
            if not raw.isdigit():
                return Response({'detail': 'Reported message not found.'}, status=400)
            target = conv.visible_messages(request.user).filter(pk=int(raw), sender=other).first()
            if target is None:
                return Response({'detail': 'Reported message not found.'}, status=400)

        obj = form.save(commit=False)
        obj.reporter = request.user
        obj.reported_user = other
        obj.message = target
        obj.message_excerpt = target.preview_text()[:300] if target else ''
        obj.save()
        return Response({'status': 'ok'})

def _place_field(place, key):
    return place[key] if isinstance(place, dict) else getattr(place, key)


class PlaceSearchAPI(ChatAPIView):
    def get(self, request, conversation_id):
        _get_conversation(request.user, conversation_id)
        q = request.query_params.get('q', '').strip()[:100]
        category = request.query_params.get('category', '')
        results = search_places(q, category) if q else []
        return Response([
            {
                'name': _place_field(p, 'name'),
                'address': _place_field(p, 'address'),
                'lat': float(_place_field(p, 'lat')),
                'lon': float(_place_field(p, 'lon')),
            }
            for p in results
        ])


class SendLocationAPI(ChatAPIView):
    def post(self, request, conversation_id):
        conv = _get_conversation(request.user, conversation_id)
        denied = _send_denied(request.user, conv)
        if denied:
            return Response({'detail': denied.content.decode()}, status=denied.status_code)
        try:
            lat = Decimal(str(request.data.get('lat', ''))).quantize(Decimal('0.000001'))
            lon = Decimal(str(request.data.get('lon', ''))).quantize(Decimal('0.000001'))
        except (InvalidOperation, ValueError):
            return Response({'detail': 'Invalid coordinates.'}, status=400)
        if not (lat.is_finite() and lon.is_finite()
                and -90 <= lat <= 90 and -180 <= lon <= 180):
            return Response({'detail': 'Invalid coordinates.'}, status=400)
        name = str(request.data.get('name', '')).strip()[:150]
        if not name:
            return Response({'detail': 'Location name is required.'}, status=400)

        msg = Message.objects.create(
            conversation=conv, sender=request.user, message_type='location',
            place_name=name, address=str(request.data.get('address', '')).strip()[:255],
            latitude=lat, longitude=lon,
        )
        _mark_sent(conv, request.user)
        return Response(MessageSerializer(msg, context={'request': request}).data, status=201)

class SendAttachmentAPI(ChatAPIView):
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, conversation_id):
        conv = _get_conversation(request.user, conversation_id)
        denied = _send_denied(request.user, conv)
        if denied:
            return Response({'detail': denied.content.decode()}, status=denied.status_code)

        upload = request.FILES.get('file')
        if upload is None:
            return Response({'detail': 'Please select a file first.'}, status=400)
        try:
            name = get_valid_filename(os.path.basename(upload.name))[:255]
        except SuspiciousFileOperation:
            return Response({'detail': 'Invalid filename.'}, status=400)

        ext = os.path.splitext(name)[1].lower()
        if ext in IMAGE_EXTS:
            kind = Message.MessageType.IMAGE
        elif ext in DOC_EXTS:
            kind = Message.MessageType.FILE
        else:
            return Response({'detail': 'Unsupported file type.'}, status=400)
        if upload.size > MAX_UPLOAD:
            return Response(
                {'detail': f'Maximum file size is {MAX_UPLOAD // (1024 * 1024)} MB.'},
                status=400,
            )

        data = upload.read()
        if kind == Message.MessageType.IMAGE:
            try:
                data = _normalize_image(data)
            except Exception:
                return Response({'detail': 'Invalid image file.'}, status=400)
            ctype = 'image/jpeg'
            name = os.path.splitext(name)[0] + '.jpg'
        else:
            ctype = mimetypes.guess_type(name)[0] or 'application/octet-stream'

        with transaction.atomic():
            msg = Message.objects.create(
                conversation=conv, sender=request.user, message_type=kind,
                attachment_name=name, attachment_type=ctype, attachment_size=len(data),
            )
            Attachment.objects.create(message=msg, data=data)
        _mark_sent(conv, request.user)
        return Response(MessageSerializer(msg, context={'request': request}).data, status=201)

SWAP_ACTIONS = {'accept', 'decline', 'cancel', 'keep', 'start', 'complete'}

class SwapActionAPI(ChatAPIView):
    """Delegates to the web swap_action view so every Swap rule stays in one place."""

    def post(self, request, conversation_id, swap_request_id, action):
        if action not in SWAP_ACTIONS:
            return Response({'detail': 'Unknown swap action.'}, status=400)
        response = web_swap_action(
            request._request, conversation_id, swap_request_id, action,
        )
        if response.status_code >= 400:
            return Response(
                {'detail': response.content.decode() or 'Action failed.'},
                status=response.status_code,
            )
        notice = ' '.join(str(m) for m in dj_messages.get_messages(request._request))
        return Response({'status': 'ok', 'notice': notice})