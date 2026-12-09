from urllib.parse import parse_qs, urlsplit
from html.parser import HTMLParser
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from django.test import Client, TestCase
from django.urls import reverse

from closet.models import Clothing
from chat.models import Block, Conversation, Message
from accounts.models import Review

from .models import Interest, SwapRequest, SwapReview


class SwapTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.viewer = get_user_model().objects.create_user(username='swap_viewer')
        cls.owner = get_user_model().objects.create_user(username='swap_owner')
        cls.items = {}
        for status in Clothing.Status.values:
            cls.items[status] = Clothing.objects.create(
                owner=cls.owner, name=f'Item {status}', status=status,
                photo=f'clothes/{status}.jpg', size=Clothing.Size.ONE,
                condition=Clothing.Condition.VERY_GOOD,
                description='Soft cotton with a relaxed fit.',
            )
        cls.own_item = Clothing.objects.create(
            owner=cls.viewer, name='My own shirt', status=Clothing.Status.BARTER,
            photo='clothes/own.jpg',
        )


class SwapPageTests(SwapTestBase):
    def test_only_swap_offers_from_other_owners_are_shown(self):
        self.client.force_login(self.viewer)
        response = self.client.get(reverse('swap:index'))
        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(response.context['items'], [
            self.items[Clothing.Status.BARTER], self.items[Clothing.Status.TOP_UP],
        ])
        for status in (Clothing.Status.PERSONAL, Clothing.Status.DONATE, Clothing.Status.SWAPPED):
            self.assertNotContains(response, f'Item {status}')
        self.assertNotContains(response, 'My own shirt')

    def test_guest_is_redirected_to_login_for_all_filters(self):
        for query in ('', '?status=barter', '?status=top_up'):
            with self.subTest(query=query):
                url = reverse('swap:index') + query
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                redirect_url = urlsplit(response['Location'])
                self.assertEqual(redirect_url.path, reverse('login'))
                self.assertEqual(parse_qs(redirect_url.query)['next'], [url])

    def test_each_offer_filter(self):
        self.client.force_login(self.viewer)
        for status in (Clothing.Status.BARTER, Clothing.Status.TOP_UP):
            with self.subTest(status=status):
                response = self.client.get(reverse('swap:index'), {'status': status})
                self.assertEqual(list(response.context['items']), [self.items[status]])
                self.assertEqual(response.context['current_status'], status)
                self.assertContains(response, 'Explore all swap options')

    def test_unsupported_filters_do_not_expose_other_statuses(self):
        self.client.force_login(self.viewer)
        for status in ('personal', 'donate', 'swapped', 'invalid'):
            with self.subTest(status=status):
                response = self.client.get(reverse('swap:index'), {'status': status})
                self.assertEqual(response.context['current_status'], '')
                self.assertCountEqual(response.context['items'], [
                    self.items[Clothing.Status.BARTER], self.items[Clothing.Status.TOP_UP],
                ])

    def test_card_uses_uploaded_photo_and_display_labels(self):
        self.client.force_login(self.viewer)
        item = self.items[Clothing.Status.TOP_UP]
        response = self.client.get(reverse('swap:index'), {'status': 'top_up'})
        self.assertContains(response, f'src="{item.photo.url}"')
        self.assertContains(response, 'Size One Size &middot; Very Good')
        self.assertContains(response, 'data-offer="Swap + top-up"')
        self.assertContains(response, 'data-owner="swap_owner"')
        self.assertContains(response, 'data-description="Soft cotton with a relaxed fit."')
        self.assertNotContains(response, 'swap-shirt.png')

    def test_empty_filter_and_empty_catalog_have_relevant_messages(self):
        self.client.force_login(self.viewer)
        Clothing.objects.filter(status=Clothing.Status.TOP_UP).update(status=Clothing.Status.PERSONAL)
        response = self.client.get(reverse('swap:index'), {'status': 'top_up'})
        self.assertContains(response, 'No matching items')
        self.assertContains(response, 'Try all swap options')
        self.assertContains(response, '<div class="swap-finished" id="swap-finished" >', html=False)

        Clothing.objects.all().update(status=Clothing.Status.PERSONAL)
        response = self.client.get(reverse('swap:index'))
        self.assertContains(response, 'No swap items yet')
        self.assertNotContains(response, '<article class="swap-card"')

    def test_missing_photo_has_a_placeholder(self):
        self.client.force_login(self.viewer)
        Clothing.objects.filter(pk=self.items[Clothing.Status.TOP_UP].pk).update(photo='')
        response = self.client.get(reverse('swap:index'), {'status': 'top_up'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'No photo available')


class InterestTests(SwapTestBase):
    def setUp(self):
        self.client.force_login(self.viewer)
        self.item = self.items[Clothing.Status.BARTER]
        self.save_url = reverse('swap:save_interest', args=[self.item.pk])

    def test_save_is_persistent_and_excluded_from_every_discovery_filter(self):
        response = self.client.post(self.save_url)
        self.assertTrue(response.json()['saved'])
        self.assertTrue(Interest.objects.filter(user=self.viewer, item=self.item).exists())
        second_browser = Client()
        second_browser.force_login(self.viewer)
        response = second_browser.get(reverse('swap:interested'))
        self.assertContains(response, self.item.name)
        self.assertContains(response, f'src="{self.item.photo.url}"')
        self.assertContains(response, 'View Details')
        self.assertContains(response, 'Remove')
        for status in ('', 'barter', 'top_up'):
            response = second_browser.get(reverse('swap:index'), {'status': status})
            self.assertNotIn(self.item, response.context['items'])
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, Clothing.Status.BARTER)

    def test_repeated_save_creates_only_one_interest(self):
        self.client.post(self.save_url)
        self.client.post(self.save_url)
        self.assertEqual(Interest.objects.filter(user=self.viewer, item=self.item).count(), 1)

    def test_top_up_item_can_be_saved(self):
        item = self.items[Clothing.Status.TOP_UP]
        response = self.client.post(reverse('swap:save_interest', args=[item.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Interest.objects.filter(user=self.viewer, item=item).exists())

    def test_login_required_to_save_or_view_interests(self):
        self.client.logout()
        self.assertEqual(self.client.post(self.save_url).status_code, 401)
        self.assertEqual(self.client.get(reverse('swap:interested')).status_code, 302)
        self.assertFalse(Interest.objects.exists())

    def test_only_available_items_from_other_users_can_be_saved(self):
        blocked = [self.own_item] + [
            self.items[status] for status in (
                Clothing.Status.PERSONAL, Clothing.Status.DONATE, Clothing.Status.SWAPPED,
            )
        ]
        for item in blocked:
            with self.subTest(item=item.name):
                response = self.client.post(reverse('swap:save_interest', args=[item.pk]))
                self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.post(reverse('swap:save_interest', args=[999999])).status_code, 404)
        self.assertFalse(Interest.objects.exists())

    def test_guest_cannot_remove_an_interest(self):
        interest = Interest.objects.create(user=self.viewer, item=self.item)
        self.client.logout()
        response = self.client.post(reverse('swap:remove_interest', args=[interest.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response['Location']).path, reverse('login'))
        self.assertTrue(Interest.objects.filter(pk=interest.pk).exists())

    def test_list_and_removal_are_scoped_to_current_user(self):
        own_interest = Interest.objects.create(user=self.viewer, item=self.item)
        other_interest = Interest.objects.create(user=self.owner, item=self.own_item)
        response = self.client.get(reverse('swap:interested'))
        self.assertEqual(list(response.context['interests']), [own_interest])
        response = self.client.post(reverse('swap:remove_interest', args=[other_interest.pk]))
        self.assertRedirects(response, reverse('swap:interested'))
        self.assertTrue(Interest.objects.filter(pk=other_interest.pk).exists())

    def test_remove_restores_item_to_discovery(self):
        interest = Interest.objects.create(user=self.viewer, item=self.item)
        response = self.client.post(reverse('swap:remove_interest', args=[interest.pk]))
        self.assertRedirects(response, reverse('swap:interested'))
        self.assertFalse(Interest.objects.filter(pk=interest.pk).exists())
        self.assertContains(self.client.get(reverse('swap:interested')), 'No saved pieces yet')
        response = self.client.get(reverse('swap:index'), {'status': 'barter'})
        self.assertIn(self.item, response.context['items'])

    def test_unavailable_items_do_not_leak_details(self):
        Interest.objects.create(user=self.viewer, item=self.item)
        for status in (Clothing.Status.PERSONAL, Clothing.Status.DONATE, Clothing.Status.SWAPPED):
            with self.subTest(status=status):
                Clothing.objects.filter(pk=self.item.pk).update(status=status)
                response = self.client.get(reverse('swap:interested'))
                self.assertContains(response, 'Item no longer available')
                self.assertContains(response, 'Remove')
                self.assertNotContains(response, self.item.name)
                self.assertNotContains(response, self.item.photo.url)
                self.assertNotContains(response, self.item.description)
                self.assertNotContains(response, 'data-owner="swap_owner"')

    def test_state_changes_require_post_and_csrf(self):
        interest = Interest.objects.create(user=self.viewer, item=self.item)
        remove_url = reverse('swap:remove_interest', args=[interest.pk])
        self.assertEqual(self.client.get(self.save_url).status_code, 405)
        self.assertEqual(self.client.get(remove_url).status_code, 405)
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.viewer)
        self.assertEqual(browser.post(self.save_url).status_code, 403)
        self.assertEqual(browser.post(remove_url).status_code, 403)
        browser.get(reverse('swap:index'))
        token = browser.cookies['csrftoken'].value
        self.assertEqual(browser.post(self.save_url, HTTP_X_CSRFTOKEN=token).status_code, 200)
        self.assertEqual(browser.post(remove_url, HTTP_X_CSRFTOKEN=token).status_code, 302)

    def test_empty_list_has_a_link_back_to_discovery(self):
        response = self.client.get(reverse('swap:interested'))
        self.assertContains(response, 'No saved pieces yet')
        self.assertContains(response, f'href="{reverse("swap:index")}"')


class SwapRequestTests(SwapTestBase):
    def setUp(self):
        self.item = self.items[Clothing.Status.BARTER]
        self.client.force_login(self.viewer)
        self.save_url = reverse('swap:save_interest', args=[self.item.pk])
        self.incoming_url = reverse('swap:requests_incoming')
        self.outgoing_url = reverse('swap:requests_outgoing')

    def send_request(self):
        response = self.client.post(self.save_url)
        self.assertEqual(response.status_code, 200)
        return SwapRequest.objects.get(pk=response.json()['request_id'])

    def counter(self, proposal, **fields):
        self.client.force_login(self.owner)
        return self.client.post(reverse('swap:counter_offer', args=[proposal.pk]), {
            'offered_item': self.own_item.pk, **fields,
        })

    def act(self, proposal, user, action, **fields):
        self.client.force_login(user)
        response = self.client.post(reverse('swap:update_request_status', args=[proposal.pk, action]), fields)
        proposal.refresh_from_db()
        return response

    def test_interested_creates_pending_request_without_selecting_own_item(self):
        proposal = self.send_request()
        self.assertEqual((proposal.sender, proposal.recipient, proposal.requested_item), (self.viewer, self.owner, self.item))
        self.assertEqual(proposal.status, SwapRequest.Status.PENDING)
        self.assertIsNone(proposal.offered_item)
        self.assertTrue(Interest.objects.filter(user=self.viewer, item=self.item).exists())
        self.assertEqual(Conversation.objects.count(), 1)
        self.assertEqual(Message.objects.get().swap_request_id, proposal.pk)
        for user, page in ((self.viewer, self.outgoing_url), (self.owner, self.incoming_url)):
            self.client.force_login(user)
            response = self.client.get(page)
            self.assertContains(response, self.item.name)
            self.assertContains(response, 'No counter-offer selected yet.')
            self.assertNotContains(response, 'Item no longer available')
            self.assertNotContains(response, 'Accept offer')

    def test_request_identity_and_terms_cannot_be_forged_on_interest(self):
        self.client.post(self.save_url, {
            'sender': self.owner.pk, 'recipient': self.viewer.pk, 'status': 'completed',
            'offered_item': self.own_item.pk, 'top_up_payer': 'sender', 'top_up_amount': '50000',
        })
        proposal = SwapRequest.objects.get()
        self.assertEqual((proposal.sender, proposal.recipient), (self.viewer, self.owner))
        self.assertEqual(proposal.status, SwapRequest.Status.PENDING)
        self.assertIsNone(proposal.offered_item)
        self.assertIsNone(proposal.top_up_amount)

    def test_retries_reuse_request_in_every_active_stage(self):
        proposal = self.send_request()
        for status in ('pending', 'countered', 'accepted', 'in_progress'):
            SwapRequest.objects.filter(pk=proposal.pk).update(status=status)
            response = self.client.post(self.save_url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['request_id'], proposal.pk)
            self.assertFalse(response.json()['created'])
            self.assertEqual(SwapRequest.objects.count(), 1)
        self.assertEqual(Message.objects.count(), 1)
        self.assertEqual(Message.objects.get().swap_request_id, proposal.pk)

    def test_counter_form_lists_only_requesters_available_pieces(self):
        proposal = self.send_request()
        hidden = Clothing.objects.create(owner=self.viewer, name='Private piece', status=Clothing.Status.PERSONAL)
        self.client.force_login(self.owner)
        response = self.client.get(reverse('swap:counter_offer', args=[proposal.pk]))
        self.assertEqual(list(response.context['offer_items']), [self.own_item])
        self.assertContains(response, self.own_item.name)
        self.assertContains(response, self.own_item.photo.url)
        self.assertNotContains(response, hidden.name)
        self.assertContains(response, 'Send counter-offer')
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, SwapRequest.Status.PENDING)

    def test_counter_selection_rejects_wrong_owner_and_unavailable_pieces(self):
        proposal = self.send_request()
        for value in (self.item.pk, 999999, 'invalid', ''):
            self.assertEqual(self.counter(proposal, offered_item=value).status_code, 400)
        for status in ('personal', 'donate', 'swapped'):
            Clothing.objects.filter(pk=self.own_item.pk).update(status=status)
            self.assertEqual(self.counter(proposal).status_code, 400)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, SwapRequest.Status.PENDING)
        self.assertIsNone(proposal.offered_item)

    def test_counter_choice_and_top_up_are_validated_again_after_locking(self):
        from unittest.mock import patch
        from .forms import CounterOfferForm
        proposal = self.send_request()
        original = CounterOfferForm.is_valid
        def validate_then_change(form):
            result = original(form)
            Clothing.objects.filter(pk=self.own_item.pk).update(status=Clothing.Status.PERSONAL)
            return result
        with patch.object(CounterOfferForm, 'is_valid', validate_then_change):
            self.assertEqual(self.counter(proposal).status_code, 400)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, SwapRequest.Status.PENDING)

    def test_only_recipient_can_access_counter_form_and_submit(self):
        proposal = self.send_request()
        outsider = get_user_model().objects.create_user(username='counter_outsider')
        url = reverse('swap:counter_offer', args=[proposal.pk])
        for user in (self.viewer, outsider):
            self.client.force_login(user)
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.post(url, {'offered_item': self.own_item.pk}).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)
        self.assertEqual(self.client.post(url).status_code, 302)

    def test_counter_post_requires_csrf_and_get_does_not_change_state(self):
        proposal = self.send_request()
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.owner)
        url = reverse('swap:counter_offer', args=[proposal.pk])
        self.assertEqual(browser.post(url, {'offered_item': self.own_item.pk}).status_code, 403)
        self.assertEqual(browser.get(url).status_code, 200)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, SwapRequest.Status.PENDING)
        self.assertEqual(browser.post(url, {
            'offered_item': self.own_item.pk,
            'csrfmiddlewaretoken': browser.cookies['csrftoken'].value,
        }).status_code, 302)
        self.assertEqual(browser.put(url, HTTP_X_CSRFTOKEN=browser.cookies['csrftoken'].value).status_code, 405)

    def test_counter_offer_needs_sender_decision_and_cannot_be_replaced_on_retry(self):
        proposal = self.send_request()
        self.assertRedirects(self.counter(proposal), self.incoming_url)
        proposal.refresh_from_db()
        original_time = proposal.countered_at
        self.assertIsNotNone(original_time)
        self.assertEqual(proposal.status, SwapRequest.Status.COUNTERED)
        self.assertEqual(proposal.offered_item, self.own_item)
        for action in ('accept', 'decline'):
            self.assertEqual(self.act(proposal, self.owner, action).status_code, 404)
        for action in ('start', 'complete'):
            self.act(proposal, self.viewer, action)
            self.assertEqual(proposal.status, SwapRequest.Status.COUNTERED)
        alternative = Clothing.objects.create(owner=self.viewer, name='Alternative', status=Clothing.Status.BARTER)
        self.counter(proposal, offered_item=alternative.pk)
        proposal.refresh_from_db()
        self.assertEqual(proposal.offered_item, self.own_item)
        self.assertEqual(proposal.countered_at, original_time)
        self.act(proposal, self.viewer, 'accept', offered_item=alternative.pk, status='completed')
        self.assertEqual(proposal.status, SwapRequest.Status.ACCEPTED)
        self.assertEqual(proposal.offered_item, self.own_item)
        self.assertEqual(self.item.status, Clothing.Status.BARTER)

    def test_pending_without_counter_cannot_be_accepted_or_completed(self):
        proposal = self.send_request()
        for user in (self.owner, self.viewer):
            for action in ('accept', 'start', 'complete'):
                self.act(proposal, user, action)
                self.assertEqual(proposal.status, SwapRequest.Status.PENDING)

    def test_sender_can_decline_counter_and_either_party_can_cancel_it(self):
        for actor, action, status in ((self.viewer, 'decline', 'declined'), (self.owner, 'cancel', 'cancelled'), (self.viewer, 'cancel', 'cancelled')):
            self.client.force_login(self.viewer)
            proposal = self.send_request()
            self.counter(proposal)
            self.act(proposal, actor, action)
            self.assertEqual(proposal.status, status)
            self.act(proposal, self.viewer, 'accept')
            self.assertEqual(proposal.status, status)

    def test_empty_requester_closet_explains_next_step_without_exposing_private_items(self):
        proposal = self.send_request()
        Clothing.objects.filter(pk=self.own_item.pk).update(status=Clothing.Status.PERSONAL)
        self.client.force_login(self.owner)
        response = self.client.get(reverse('swap:counter_offer', args=[proposal.pk]))
        self.assertContains(response, 'No available pieces')
        self.assertNotContains(response, 'Send counter-offer')
        self.assertNotContains(response, self.own_item.name)
        self.assertEqual(self.counter(proposal).status_code, 400)

    def test_unavailable_requested_piece_hides_details_and_rejects_counter(self):
        proposal = self.send_request()
        for status in ('personal', 'donate', 'swapped'):
            Clothing.objects.filter(pk=self.item.pk).update(status=status)
            response = self.counter(proposal)
            self.assertEqual(response.status_code, 400)
            self.assertNotContains(response, self.item.name, status_code=400)
            self.assertNotContains(response, self.item.photo.url, status_code=400)
        Clothing.objects.filter(pk=self.item.pk).update(owner=self.viewer, status=Clothing.Status.BARTER)
        self.assertEqual(self.counter(proposal).status_code, 400)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, SwapRequest.Status.PENDING)

    def test_deleted_requested_piece_preserves_request_and_can_be_declined(self):
        proposal = self.send_request()
        Clothing.objects.filter(pk=self.item.pk).update(photo='')
        self.item.delete()
        self.assertEqual(self.counter(proposal).status_code, 400)
        self.act(proposal, self.owner, 'decline')
        self.assertEqual(proposal.status, SwapRequest.Status.DECLINED)
        self.assertIsNone(proposal.requested_item)

    def test_removing_saved_interest_does_not_cancel_transaction(self):
        proposal = self.send_request()
        interest = Interest.objects.get(user=self.viewer, item=self.item)
        self.client.post(reverse('swap:remove_interest', args=[interest.pk]))
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, SwapRequest.Status.PENDING)
        self.assertEqual(self.send_request().pk, proposal.pk)

    def test_existing_saved_piece_can_send_request_without_an_offer(self):
        interest = Interest.objects.create(user=self.viewer, item=self.item)
        url = reverse('swap:propose', args=[interest.pk])
        self.assertContains(self.client.get(url), 'Send request')
        self.assertFalse(SwapRequest.objects.exists())
        self.assertRedirects(self.client.post(url), self.outgoing_url)
        self.assertIsNone(SwapRequest.objects.get().offered_item)
        self.assertEqual(Conversation.objects.count(), 1)
        self.assertEqual(Message.objects.filter(message_type=Message.MessageType.SWAP).count(), 1)

    def test_request_lists_are_private(self):
        proposal = self.send_request()
        self.assertFalse(self.client.get(self.incoming_url).context['swap_requests'])
        self.client.force_login(self.owner)
        self.assertFalse(self.client.get(self.outgoing_url).context['swap_requests'])
        outsider = get_user_model().objects.create_user(username='request_outsider')
        self.client.force_login(outsider)
        for url in (self.incoming_url, self.outgoing_url):
            response = self.client.get(url)
            self.assertFalse(response.context['swap_requests'])
            self.assertNotContains(response, self.item.name)
        for action in ('accept', 'decline', 'cancel', 'start', 'complete', 'keep'):
            self.assertEqual(self.act(proposal, outsider, action).status_code, 404)

    def test_counter_badge_and_actions_follow_whose_turn_it_is(self):
        proposal = self.send_request()
        self.client.force_login(self.owner)
        incoming = self.client.get(self.incoming_url)
        self.assertEqual(incoming.context['pending_incoming_count'], 1)
        self.assertContains(incoming, 'Choose counter-offer')
        self.counter(proposal)
        incoming = self.client.get(self.incoming_url)
        self.assertEqual(incoming.context['pending_request_count'], 0)
        self.assertNotContains(incoming, 'Accept counter-offer')
        self.client.force_login(self.viewer)
        outgoing = self.client.get(self.outgoing_url)
        self.assertEqual(outgoing.context['pending_outgoing_count'], 1)
        self.assertEqual(outgoing.context['pending_request_count'], 1)
        self.assertContains(outgoing, 'Outgoing (1)')
        self.assertContains(outgoing, 'Accept counter-offer')
        self.assertContains(outgoing, 'Decline counter-offer')
        self.act(proposal, self.viewer, 'accept')
        self.assertEqual(self.client.get(self.outgoing_url).context['pending_request_count'], 0)

    def test_complete_new_workflow_requires_start_and_both_confirmations(self):
        proposal = self.send_request()
        self.counter(proposal)
        self.act(proposal, self.viewer, 'accept')
        self.act(proposal, self.owner, 'complete')
        self.assertEqual(proposal.status, SwapRequest.Status.ACCEPTED)
        self.assertIsNone(proposal.recipient_confirmed_at)
        self.assertContains(self.client.get(self.incoming_url), 'Start exchange')
        self.act(proposal, self.owner, 'start')
        started_at = proposal.status_changed_at
        self.assertEqual(proposal.status, SwapRequest.Status.IN_PROGRESS)
        self.act(proposal, self.viewer, 'start')
        self.assertEqual(proposal.status_changed_at, started_at)
        self.act(proposal, self.viewer, 'complete')
        self.assertEqual(proposal.status, SwapRequest.Status.IN_PROGRESS)
        self.act(proposal, self.owner, 'complete')
        self.assertEqual(proposal.status, SwapRequest.Status.COMPLETED)
        for piece in (self.item, self.own_item):
            piece.refresh_from_db()
            self.assertEqual(piece.status, Clothing.Status.SWAPPED)
        self.assertEqual(Message.objects.filter(swap_request=proposal).count(), 1)
        self.assertTrue(Message.objects.filter(content__contains='Swap completed by both people.').exists())

    def test_start_requires_post_csrf_available_items_and_no_cancellation(self):
        proposal = self.send_request()
        self.counter(proposal)
        self.act(proposal, self.viewer, 'accept')
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.owner)
        url = reverse('swap:update_request_status', args=[proposal.pk, 'start'])
        self.assertEqual(browser.get(url).status_code, 405)
        self.assertEqual(browser.post(url).status_code, 403)
        self.act(proposal, self.owner, 'cancel')
        self.act(proposal, self.viewer, 'start')
        self.assertEqual(proposal.status, SwapRequest.Status.ACCEPTED)
        self.act(proposal, self.viewer, 'keep')
        Clothing.objects.filter(pk=self.item.pk).update(status=Clothing.Status.PERSONAL)
        self.act(proposal, self.viewer, 'start')
        self.assertEqual(proposal.status, SwapRequest.Status.ACCEPTED)

    def test_counter_rechecks_availability_when_sender_accepts(self):
        proposal = self.send_request()
        self.counter(proposal)
        for piece in (self.item, self.own_item):
            for status in ('personal', 'donate', 'swapped'):
                Clothing.objects.filter(pk=piece.pk).update(status=status)
                self.act(proposal, self.viewer, 'accept')
                self.assertEqual(proposal.status, SwapRequest.Status.COUNTERED)
            Clothing.objects.filter(pk=piece.pk).update(status=Clothing.Status.BARTER)
        Clothing.objects.filter(pk=self.own_item.pk).update(owner=self.owner)
        self.act(proposal, self.viewer, 'accept')
        self.assertEqual(proposal.status, SwapRequest.Status.COUNTERED)

    def test_completed_exchange_closes_other_counter_offers(self):
        proposal = self.send_request()
        self.counter(proposal)
        outsider = get_user_model().objects.create_user(username='competing_requester')
        other_item = Clothing.objects.create(owner=outsider, name='Other piece', status='barter')
        competing = SwapRequest.objects.create(sender=outsider, recipient=self.owner, requested_item=self.item, offered_item=other_item, status='countered')
        self.act(proposal, self.viewer, 'accept')
        self.act(competing, outsider, 'accept')
        self.assertEqual(competing.status, SwapRequest.Status.COUNTERED)
        self.act(proposal, self.owner, 'start')
        self.act(proposal, self.viewer, 'complete')
        self.act(proposal, self.owner, 'complete')
        competing.refresh_from_db()
        self.assertEqual(competing.status, SwapRequest.Status.CANCELLED)

    def test_database_prevents_duplicate_active_request_across_stages(self):
        proposal = self.send_request()
        for status in ('pending', 'countered', 'accepted', 'in_progress'):
            SwapRequest.objects.filter(pk=proposal.pk).update(status=status)
            with self.assertRaises(IntegrityError), transaction.atomic():
                SwapRequest.objects.create(sender=self.viewer, recipient=self.owner, requested_item=self.item)

    def test_request_reuses_existing_chat_and_preserves_messages(self):
        conversation = Conversation.objects.create(user1=self.owner, user2=self.viewer)
        message = Message.objects.create(conversation=conversation, sender=self.owner, content='Hello!')
        proposal = self.send_request()
        interest = Interest.objects.get(user=self.viewer, item=self.item)
        url = reverse('swap:propose', args=[interest.pk])
        self.assertRedirects(self.client.post(url), reverse('chat:room', args=[conversation.pk]))
        self.assertEqual(Conversation.objects.count(), 1)
        self.assertEqual(list(conversation.messages.filter(message_type=Message.MessageType.TEXT)), [message])
        self.assertEqual(conversation.messages.filter(swap_request=proposal).count(), 1)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, SwapRequest.Status.PENDING)

class SwapRequestDecisionTests(SwapTestBase):
    def setUp(self):
        self.item = self.items[Clothing.Status.BARTER]
        self.proposal = SwapRequest.objects.create(
            sender=self.viewer, recipient=self.owner,
            offered_item=self.own_item, requested_item=self.item,
        )

    def action_url(self, action):
        return reverse('swap:update_request_status', args=[self.proposal.pk, action])

    def test_recipient_can_accept_without_marking_items_swapped(self):
        self.client.force_login(self.owner)
        self.assertRedirects(self.client.post(self.action_url('accept')), reverse('swap:requests_incoming'))
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, SwapRequest.Status.ACCEPTED)
        self.assertIsNotNone(self.proposal.status_changed_at)
        for item in (self.item, self.own_item):
            item.refresh_from_db()
            self.assertEqual(item.status, Clothing.Status.BARTER)
        for user, page in ((self.owner, 'swap:requests_incoming'), (self.viewer, 'swap:requests_outgoing')):
            self.client.force_login(user)
            response = self.client.get(reverse(page))
            self.assertContains(response, 'Accepted')
            self.assertNotContains(response, self.action_url('accept'))
            self.assertContains(response, 'Request cancellation')

    def test_recipient_can_decline_and_sender_can_cancel(self):
        for user, action, status, destination in (
            (self.owner, 'decline', SwapRequest.Status.DECLINED, 'swap:requests_incoming'),
            (self.viewer, 'cancel', SwapRequest.Status.CANCELLED, 'swap:requests_outgoing'),
        ):
            with self.subTest(action=action):
                SwapRequest.objects.filter(pk=self.proposal.pk).update(status=SwapRequest.Status.PENDING)
                self.client.force_login(user)
                self.assertRedirects(self.client.post(self.action_url(action)), reverse(destination))
                self.proposal.refresh_from_db()
                self.assertEqual(self.proposal.status, status)
                self.assertIsNotNone(self.proposal.status_changed_at)
                self.assertContains(self.client.get(reverse(destination)), self.proposal.get_status_display())

    def test_wrong_participant_or_outsider_cannot_change_status(self):
        outsider = get_user_model().objects.create_user(username='decision_outsider')
        for user, actions in (
            (self.viewer, ('accept', 'decline')),
            (self.owner, ('cancel',)),
            (outsider, ('accept', 'decline', 'cancel')),
        ):
            self.client.force_login(user)
            for action in actions:
                self.assertEqual(self.client.post(self.action_url(action)).status_code, 404)
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, SwapRequest.Status.PENDING)
        self.assertIsNone(self.proposal.status_changed_at)

    def test_decision_requires_login_post_and_csrf(self):
        self.assertEqual(self.client.post(self.action_url('accept')).status_code, 302)
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.owner)
        self.assertEqual(browser.get(self.action_url('accept')).status_code, 405)
        self.assertEqual(browser.post(self.action_url('accept')).status_code, 403)
        browser.get(reverse('swap:requests_incoming'))
        self.assertEqual(browser.post(self.action_url('accept'), {
            'csrfmiddlewaretoken': browser.cookies['csrftoken'].value,
        }).status_code, 302)
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, SwapRequest.Status.ACCEPTED)

    def test_unknown_action_does_not_change_status(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(self.action_url('unknown')).status_code, 400)
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, SwapRequest.Status.PENDING)

    def test_final_decision_cannot_be_overwritten_by_stale_buttons(self):
        for first_action, user in (('decline', self.owner), ('cancel', self.viewer)):
            SwapRequest.objects.filter(pk=self.proposal.pk).update(status=SwapRequest.Status.PENDING)
            self.client.force_login(user)
            self.client.post(self.action_url(first_action))
            self.proposal.refresh_from_db()
            original = (self.proposal.status, self.proposal.status_changed_at)
            for action, actor in (('accept', self.owner), ('decline', self.owner), ('cancel', self.viewer)):
                self.client.force_login(actor)
                self.client.post(self.action_url(action))
                self.proposal.refresh_from_db()
                self.assertEqual((self.proposal.status, self.proposal.status_changed_at), original)

    def test_unavailable_or_changed_owner_items_cannot_be_accepted(self):
        self.client.force_login(self.owner)
        for item in (self.item, self.own_item):
            for status in (Clothing.Status.PERSONAL, Clothing.Status.DONATE, Clothing.Status.SWAPPED):
                Clothing.objects.filter(pk=item.pk).update(status=status)
                self.client.post(self.action_url('accept'))
                self.proposal.refresh_from_db()
                self.assertEqual(self.proposal.status, SwapRequest.Status.PENDING)
            Clothing.objects.filter(pk=item.pk).update(status=Clothing.Status.BARTER)
        Clothing.objects.filter(pk=self.own_item.pk).update(owner=self.owner)
        self.client.post(self.action_url('accept'))
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, SwapRequest.Status.PENDING)

    def test_deleted_item_can_be_declined_but_not_accepted(self):
        Clothing.objects.filter(pk=self.own_item.pk).update(photo='')
        self.own_item.delete()
        self.client.force_login(self.owner)
        self.client.post(self.action_url('accept'))
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, SwapRequest.Status.PENDING)
        self.client.post(self.action_url('decline'))
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, SwapRequest.Status.DECLINED)

    def test_overlapping_items_in_either_position_cannot_be_accepted_twice(self):
        self.client.force_login(self.owner)
        self.client.post(self.action_url('accept'))
        other = get_user_model().objects.create_user(username='another_sender')
        other_item = Clothing.objects.create(owner=other, name='Another piece', status=Clothing.Status.BARTER)
        for offered, requested, sender, recipient in (
            (other_item, self.item, other, self.owner),
            (self.own_item, other_item, self.viewer, other),
            (self.item, other_item, self.owner, other),
            (other_item, self.own_item, other, self.viewer),
        ):
            proposal = SwapRequest.objects.create(
                sender=sender, recipient=recipient, offered_item=offered, requested_item=requested,
            )
            self.client.force_login(recipient)
            self.client.post(reverse('swap:update_request_status', args=[proposal.pk, 'accept']))
            proposal.refresh_from_db()
            self.assertEqual(proposal.status, SwapRequest.Status.PENDING)
        self.assertEqual(SwapRequest.objects.filter(status=SwapRequest.Status.ACCEPTED).count(), 1)

    def test_declined_or_cancelled_request_allows_new_offer(self):
        interest = Interest.objects.create(user=self.viewer, item=self.item)
        for status in (SwapRequest.Status.DECLINED, SwapRequest.Status.CANCELLED):
            SwapRequest.objects.filter(sender=self.viewer, requested_item=self.item).update(status=status)
            self.client.force_login(self.viewer)
            self.client.post(reverse('swap:propose', args=[interest.pk]), {'offered_item': self.own_item.pk})
            self.assertEqual(SwapRequest.objects.filter(status=SwapRequest.Status.PENDING).count(), 1)

    def test_accepted_request_continues_chat_instead_of_creating_duplicate_offer(self):
        interest = Interest.objects.create(user=self.viewer, item=self.item)
        self.client.force_login(self.owner)
        self.client.post(self.action_url('accept'))
        self.client.force_login(self.viewer)
        response = self.client.post(reverse('swap:propose', args=[interest.pk]), {'offered_item': self.own_item.pk})
        self.assertRedirects(response, reverse('chat:room', args=[Conversation.objects.get().pk]))
        self.assertEqual(SwapRequest.objects.count(), 1)
        self.assertContains(self.client.get(reverse('swap:interested')), 'Open chat')

    def test_buttons_match_participant_role(self):
        self.client.force_login(self.owner)
        incoming = self.client.get(reverse('swap:requests_incoming'))
        self.assertContains(incoming, self.action_url('accept'))
        self.assertContains(incoming, self.action_url('decline'))
        self.assertNotContains(incoming, self.action_url('cancel'))
        self.client.force_login(self.viewer)
        outgoing = self.client.get(reverse('swap:requests_outgoing'))
        self.assertContains(outgoing, self.action_url('cancel'))
        self.assertNotContains(outgoing, self.action_url('accept'))
        self.assertNotContains(outgoing, self.action_url('decline'))


class SwapLifecycleTests(SwapTestBase):
    def setUp(self):
        self.item = self.items[Clothing.Status.BARTER]
        self.proposal = SwapRequest.objects.create(
            sender=self.viewer, recipient=self.owner,
            offered_item=self.own_item, requested_item=self.item,
            status=SwapRequest.Status.IN_PROGRESS,
        )
        self.outsider = get_user_model().objects.create_user(username='lifecycle_outsider')
        self.third_item = Clothing.objects.create(
            owner=self.outsider, name='Third piece', status=Clothing.Status.TOP_UP,
        )

    def action_url(self, action):
        return reverse('swap:update_request_status', args=[self.proposal.pk, action])

    def act(self, user, action):
        self.client.force_login(user)
        response = self.client.post(self.action_url(action))
        self.proposal.refresh_from_db()
        return response

    def test_both_people_must_confirm_in_either_order(self):
        for first, second in ((self.viewer, self.owner), (self.owner, self.viewer)):
            with self.subTest(first=first.username):
                SwapRequest.objects.filter(pk=self.proposal.pk).update(
                    status=SwapRequest.Status.IN_PROGRESS, sender_confirmed_at=None, recipient_confirmed_at=None,
                )
                Clothing.objects.filter(pk__in=[self.item.pk, self.own_item.pk]).update(status=Clothing.Status.BARTER)
                self.act(first, 'complete')
                self.assertEqual(self.proposal.status, SwapRequest.Status.IN_PROGRESS)
                self.assertEqual(bool(self.proposal.sender_confirmed_at), first == self.viewer)
                self.assertEqual(bool(self.proposal.recipient_confirmed_at), first == self.owner)
                self.item.refresh_from_db()
                self.own_item.refresh_from_db()
                self.assertEqual(self.item.status, Clothing.Status.BARTER)
                self.assertEqual(self.own_item.status, Clothing.Status.BARTER)
                self.act(second, 'complete')
                self.assertEqual(self.proposal.status, SwapRequest.Status.COMPLETED)
                self.assertIsNotNone(self.proposal.sender_confirmed_at)
                self.assertIsNotNone(self.proposal.recipient_confirmed_at)
                self.item.refresh_from_db()
                self.own_item.refresh_from_db()
                self.assertEqual(self.item.status, Clothing.Status.SWAPPED)
                self.assertEqual(self.own_item.status, Clothing.Status.SWAPPED)
                self.assertEqual(self.item.owner_id, self.owner.pk)
                self.assertEqual(self.own_item.owner_id, self.viewer.pk)

    def test_repeat_confirmation_cannot_confirm_for_other_person(self):
        self.act(self.viewer, 'complete')
        first_time = self.proposal.sender_confirmed_at
        self.client.post(self.action_url('complete'), {'recipient_confirmed_at': '2026-10-27', 'status': 'completed'})
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.sender_confirmed_at, first_time)
        self.assertIsNone(self.proposal.recipient_confirmed_at)
        self.assertEqual(self.proposal.status, SwapRequest.Status.IN_PROGRESS)

    def test_completion_is_terminal_and_history_still_shows_pieces(self):
        self.act(self.viewer, 'complete')
        self.act(self.owner, 'complete')
        completion_time = self.proposal.status_changed_at
        for user in (self.viewer, self.owner):
            for action in ('complete', 'cancel', 'keep'):
                self.act(user, action)
                self.assertEqual(self.proposal.status, SwapRequest.Status.COMPLETED)
                self.assertEqual(self.proposal.status_changed_at, completion_time)
        self.client.force_login(self.viewer)
        response = self.client.get(reverse('swap:requests_outgoing'))
        self.assertContains(response, 'Completed')
        self.assertContains(response, self.item.name)
        self.assertContains(response, self.own_item.name)
        self.assertNotContains(response, 'Confirm completed')
        self.assertNotContains(response, 'Request cancellation')

    def test_accepted_items_are_excluded_from_discovery_in_all_filters(self):
        self.client.force_login(self.outsider)
        for status in ('', 'barter', 'top_up'):
            response = self.client.get(reverse('swap:index'), {'status': status})
            self.assertNotIn(self.item, response.context['items'])
            self.assertNotIn(self.own_item, response.context['items'])
        for item in (self.item, self.own_item):
            response = self.client.post(reverse('swap:save_interest', args=[item.pk]))
            self.assertEqual(response.status_code, 404)

    def test_reserved_target_cannot_receive_new_offer_and_is_labelled_in_saved_list(self):
        interest = Interest.objects.create(user=self.outsider, item=self.item)
        self.client.force_login(self.outsider)
        url = reverse('swap:propose', args=[interest.pk])
        response = self.client.get(reverse('swap:interested'))
        self.assertContains(response, 'currently reserved')
        self.assertNotContains(response, f'href="{url}"')
        self.assertEqual(self.client.post(url, {'offered_item': self.third_item.pk}).status_code, 400)
        self.assertEqual(SwapRequest.objects.count(), 1)

    def test_reserved_own_item_is_excluded_from_form_and_rejected_on_post(self):
        other_request = SwapRequest.objects.create(sender=self.viewer, recipient=self.outsider, requested_item=self.third_item)
        self.client.force_login(self.outsider)
        url = reverse('swap:counter_offer', args=[other_request.pk])
        response = self.client.get(url)
        self.assertNotIn(self.own_item, response.context['form'].fields['offered_item'].queryset)
        self.assertEqual(self.client.post(url, {'offered_item': self.own_item.pk}).status_code, 400)
        other_request.refresh_from_db()
        self.assertIsNone(other_request.offered_item)
        self.assertEqual(other_request.status, SwapRequest.Status.PENDING)

    def test_cancellation_needs_both_people_and_releases_pieces(self):
        for first, second in ((self.viewer, self.owner), (self.owner, self.viewer)):
            with self.subTest(first=first.username):
                SwapRequest.objects.filter(pk=self.proposal.pk).update(
                    status=SwapRequest.Status.IN_PROGRESS,
                    cancellation_requested_by=None, cancellation_requested_at=None,
                )
                self.act(first, 'cancel')
                self.assertEqual(self.proposal.status, SwapRequest.Status.IN_PROGRESS)
                self.assertEqual(self.proposal.cancellation_requested_by_id, first.pk)
                self.act(first, 'cancel')
                self.assertEqual(self.proposal.status, SwapRequest.Status.IN_PROGRESS)
                self.client.force_login(self.outsider)
                self.assertNotIn(self.item, self.client.get(reverse('swap:index')).context['items'])
                self.act(second, 'cancel')
                self.assertEqual(self.proposal.status, SwapRequest.Status.CANCELLED)
                self.client.force_login(self.outsider)
                items = self.client.get(reverse('swap:index')).context['items']
                self.assertIn(self.item, items)
                self.assertIn(self.own_item, items)
                self.item.refresh_from_db()
                self.assertEqual(self.item.status, Clothing.Status.BARTER)

    def test_requested_cancellation_blocks_completion_until_dismissed(self):
        self.act(self.viewer, 'complete')
        self.act(self.owner, 'cancel')
        self.act(self.owner, 'complete')
        self.assertEqual(self.proposal.status, SwapRequest.Status.IN_PROGRESS)
        self.assertIsNone(self.proposal.recipient_confirmed_at)
        self.act(self.viewer, 'keep')
        self.assertIsNone(self.proposal.cancellation_requested_by_id)
        self.assertIsNone(self.proposal.cancellation_requested_at)
        self.act(self.owner, 'complete')
        self.assertEqual(self.proposal.status, SwapRequest.Status.COMPLETED)

    def test_cancellation_can_be_withdrawn_by_requester(self):
        self.act(self.owner, 'cancel')
        self.act(self.owner, 'keep')
        self.assertEqual(self.proposal.status, SwapRequest.Status.IN_PROGRESS)
        self.assertIsNone(self.proposal.cancellation_requested_by_id)

    def test_cancellation_after_one_confirmation_does_not_mark_items_swapped(self):
        self.act(self.viewer, 'complete')
        self.act(self.viewer, 'cancel')
        self.act(self.owner, 'cancel')
        self.act(self.owner, 'complete')
        self.assertEqual(self.proposal.status, SwapRequest.Status.CANCELLED)
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, Clothing.Status.BARTER)

    def test_unavailable_items_block_completion_but_can_still_cancel(self):
        self.act(self.viewer, 'complete')
        Clothing.objects.filter(pk=self.item.pk).update(status=Clothing.Status.PERSONAL)
        self.act(self.owner, 'complete')
        self.assertEqual(self.proposal.status, SwapRequest.Status.IN_PROGRESS)
        self.assertIsNone(self.proposal.recipient_confirmed_at)
        self.act(self.viewer, 'cancel')
        self.act(self.owner, 'cancel')
        self.assertEqual(self.proposal.status, SwapRequest.Status.CANCELLED)
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, Clothing.Status.PERSONAL)

    def test_deleted_item_blocks_completion_without_partial_update(self):
        self.act(self.viewer, 'complete')
        Clothing.objects.filter(pk=self.item.pk).update(photo='')
        self.item.delete()
        self.act(self.owner, 'complete')
        self.assertEqual(self.proposal.status, SwapRequest.Status.IN_PROGRESS)
        self.assertIsNone(self.proposal.recipient_confirmed_at)
        self.own_item.refresh_from_db()
        self.assertEqual(self.own_item.status, Clothing.Status.BARTER)

    def test_ownership_change_blocks_completion(self):
        self.act(self.viewer, 'complete')
        Clothing.objects.filter(pk=self.own_item.pk).update(owner=self.outsider)
        self.act(self.owner, 'complete')
        self.assertEqual(self.proposal.status, SwapRequest.Status.IN_PROGRESS)
        self.assertIsNone(self.proposal.recipient_confirmed_at)

    def test_other_pending_offers_for_completed_pieces_are_closed(self):
        overlap = SwapRequest.objects.create(
            sender=self.outsider, recipient=self.owner,
            offered_item=self.third_item, requested_item=self.item,
        )
        unrelated = SwapRequest.objects.create(
            sender=self.outsider, recipient=self.owner,
            offered_item=self.third_item, requested_item=self.items[Clothing.Status.TOP_UP],
        )
        self.act(self.viewer, 'complete')
        self.act(self.owner, 'complete')
        overlap.refresh_from_db()
        unrelated.refresh_from_db()
        self.assertEqual(overlap.status, SwapRequest.Status.CANCELLED)
        self.assertEqual(unrelated.status, SwapRequest.Status.PENDING)
        self.third_item.refresh_from_db()
        self.assertEqual(self.third_item.status, Clothing.Status.TOP_UP)

    def test_only_participants_can_confirm_cancel_or_keep(self):
        for action in ('complete', 'cancel', 'keep'):
            self.assertEqual(self.act(self.outsider, action).status_code, 404)
        self.assertIsNone(self.proposal.sender_confirmed_at)
        self.assertIsNone(self.proposal.recipient_confirmed_at)
        self.assertIsNone(self.proposal.cancellation_requested_by_id)

    def test_new_actions_require_post_and_csrf(self):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.viewer)
        for action in ('complete', 'cancel', 'keep'):
            self.assertEqual(browser.get(self.action_url(action)).status_code, 405)
            self.assertEqual(browser.post(self.action_url(action)).status_code, 403)
        browser.get(reverse('swap:requests_outgoing'))
        self.assertEqual(browser.post(self.action_url('complete'), {
            'csrfmiddlewaretoken': browser.cookies['csrftoken'].value,
        }).status_code, 302)
        self.proposal.refresh_from_db()
        self.assertIsNotNone(self.proposal.sender_confirmed_at)

    def test_pending_request_cannot_be_completed(self):
        SwapRequest.objects.filter(pk=self.proposal.pk).update(status=SwapRequest.Status.PENDING)
        self.act(self.viewer, 'complete')
        self.act(self.owner, 'complete')
        self.assertEqual(self.proposal.status, SwapRequest.Status.PENDING)
        self.assertIsNone(self.proposal.sender_confirmed_at)
        self.assertIsNone(self.proposal.recipient_confirmed_at)

    def test_confirmation_and_cancellation_controls_reflect_each_person(self):
        self.act(self.viewer, 'complete')
        response = self.client.get(reverse('swap:requests_outgoing'))
        self.assertNotContains(response, 'Confirm completed')
        self.assertContains(response, f'{self.viewer.username}: confirmed')
        self.act(self.viewer, 'cancel')
        response = self.client.get(reverse('swap:requests_outgoing'))
        self.assertContains(response, 'Withdraw cancellation')
        self.assertNotContains(response, 'Agree to cancel')
        self.client.force_login(self.owner)
        response = self.client.get(reverse('swap:requests_incoming'))
        self.assertContains(response, 'Agree to cancel')
        self.assertContains(response, 'Keep swap')
        self.assertNotContains(response, 'Confirm completed')


class SwapTopUpTests(SwapTestBase):
    def setUp(self):
        self.item = self.items[Clothing.Status.TOP_UP]
        self.new_request()

    def new_request(self):
        self.client.force_login(self.viewer)
        response = self.client.post(reverse('swap:save_interest', args=[self.item.pk]))
        self.proposal = SwapRequest.objects.get(pk=response.json()['request_id'])
        self.url = reverse('swap:counter_offer', args=[self.proposal.pk])
        self.client.force_login(self.owner)

    def submit(self, payer='sender', amount='50000'):
        return self.client.post(self.url, {
            'offered_item': self.own_item.pk,
            'top_up_payer': payer,
            'top_up_amount': amount,
        })

    def test_both_payer_choices_are_saved_and_shown_to_both_people(self):
        for payer in ('sender', 'recipient'):
            with self.subTest(payer=payer):
                self.new_request()
                response = self.submit(payer)
                proposal = SwapRequest.objects.get(status=SwapRequest.Status.COUNTERED)
                self.assertEqual(proposal.top_up_payer, payer)
                self.assertEqual(proposal.top_up_amount, Decimal('50000'))
                self.assertRedirects(response, reverse('swap:requests_incoming'))
                payer_user, payee = (self.viewer, self.owner) if payer == 'sender' else (self.owner, self.viewer)
                for user, page in ((self.viewer, 'swap:requests_outgoing'), (self.owner, 'swap:requests_incoming')):
                    self.client.force_login(user)
                    page_response = self.client.get(reverse(page))
                    self.assertContains(page_response, f'{payer_user.username} pays Rp 50.000 to {payee.username}.')
                    self.assertContains(page_response, 'Proposed terms')
                    if user == self.viewer:
                        self.assertContains(page_response, 'Accept swap &amp; top-up')
                proposal.status = SwapRequest.Status.DECLINED
                proposal.save(update_fields=['status'])
        self.assertEqual(Message.objects.filter(message_type=Message.MessageType.SWAP).count(), 2)
        self.assertEqual(Message.objects.filter(content__contains='Rp 50.000').count(), 2)

    def test_no_top_up_supports_both_new_and_existing_form_submissions(self):
        for fields in ({}, {'top_up_payer': 'none', 'top_up_amount': ''}):
            with self.subTest(fields=fields):
                self.new_request()
                response = self.client.post(self.url, {'offered_item': self.own_item.pk, **fields})
                self.assertEqual(response.status_code, 302)
                proposal = SwapRequest.objects.get(status=SwapRequest.Status.COUNTERED)
                self.assertEqual(proposal.top_up_payer, SwapRequest.TopUpPayer.NONE)
                self.assertIsNone(proposal.top_up_amount)
                self.assertContains(self.client.get(reverse('swap:requests_incoming')), 'No top-up. Pieces only.')
                proposal.status = SwapRequest.Status.CANCELLED
                proposal.save(update_fields=['status'])

    def test_invalid_terms_do_not_change_request_or_add_chat_messages(self):
        for payer, amount, field in (
            ('sender', '', 'top_up_amount'),
            ('recipient', '0', 'top_up_amount'),
            ('sender', '-500', 'top_up_amount'),
            ('sender', '1.50', 'top_up_amount'),
            ('sender', '1000000000000', 'top_up_amount'),
            ('sender', 'abc', 'top_up_amount'),
            ('sender', 'NaN', 'top_up_amount'),
            ('sender', '50.000', 'top_up_amount'),
            ('none', '50000', 'top_up_amount'),
            ('outsider', '50000', 'top_up_payer'),
        ):
            with self.subTest(payer=payer, amount=amount):
                response = self.submit(payer, amount)
                self.assertEqual(response.status_code, 400)
                self.assertIn(field, response.context['form'].errors)
                self.proposal.refresh_from_db()
                self.assertEqual(self.proposal.status, SwapRequest.Status.PENDING)
                self.assertIsNone(self.proposal.offered_item)
                self.assertIsNone(self.proposal.top_up_amount)
                self.assertEqual(Conversation.objects.count(), 1)
                self.assertEqual(Message.objects.count(), 1)
                self.assertEqual(Message.objects.get().message_type, Message.MessageType.SWAP)

    def test_two_barter_items_cannot_have_top_up_but_offered_top_up_item_can(self):
        self.item.status = Clothing.Status.BARTER
        self.item.save(update_fields=['status'])
        response = self.submit()
        self.assertEqual(response.status_code, 400)
        self.assertIn('top_up_payer', response.context['form'].errors)
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, SwapRequest.Status.PENDING)
        self.own_item.status = Clothing.Status.TOP_UP
        self.own_item.save(update_fields=['status'])
        self.assertEqual(self.submit().status_code, 302)
        self.assertEqual(SwapRequest.objects.get().top_up_amount, Decimal('50000'))

    def test_invalid_form_keeps_the_selected_payer_and_amount(self):
        response = self.submit('recipient', '-1')
        self.assertContains(response, '<option value="recipient" selected>', status_code=400)
        self.assertEqual(response.context['form']['top_up_amount'].value(), '-1')
        self.assertContains(response, 'id="top-up-amount-errors"', status_code=400)

    def test_retry_cannot_overwrite_existing_counter_terms(self):
        self.submit()
        proposal = SwapRequest.objects.get()
        response = self.submit('recipient', '90000')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(SwapRequest.objects.count(), 1)
        proposal.refresh_from_db()
        self.assertEqual(proposal.top_up_payer, 'sender')
        self.assertEqual(proposal.top_up_amount, Decimal('50000'))

    def test_accept_and_complete_preserve_original_terms_despite_posted_changes(self):
        self.submit('recipient')
        proposal = SwapRequest.objects.get()
        self.client.force_login(self.viewer)
        self.client.post(reverse('swap:update_request_status', args=[proposal.pk, 'accept']), {
            'top_up_payer': 'sender', 'top_up_amount': '1',
        })
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, SwapRequest.Status.ACCEPTED)
        self.client.post(reverse('swap:update_request_status', args=[proposal.pk, 'start']))
        response = self.client.get(reverse('swap:requests_outgoing'))
        self.assertContains(response, 'Agreed terms')
        self.assertContains(response, 'Make sure the agreed top-up has also been settled.')
        for user in (self.owner, self.viewer):
            self.client.force_login(user)
            self.client.post(reverse('swap:update_request_status', args=[proposal.pk, 'complete']))
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, SwapRequest.Status.COMPLETED)
        self.assertEqual(proposal.top_up_payer, 'recipient')
        self.assertEqual(proposal.top_up_amount, Decimal('50000'))
        self.assertContains(self.client.get(reverse('swap:requests_outgoing')), 'Rp 50.000')

    def test_cancelled_request_retains_terms_and_new_offer_can_change_them(self):
        self.submit()
        original = SwapRequest.objects.get()
        self.client.post(reverse('swap:update_request_status', args=[original.pk, 'cancel']))
        self.new_request()
        self.assertEqual(self.submit('recipient', '75000').status_code, 302)
        original.refresh_from_db()
        self.assertEqual(original.status, SwapRequest.Status.CANCELLED)
        self.assertEqual(original.top_up_amount, Decimal('50000'))
        latest = SwapRequest.objects.get(status=SwapRequest.Status.COUNTERED)
        self.assertEqual(latest.top_up_payer, 'recipient')
        self.assertEqual(latest.top_up_amount, Decimal('75000'))

    def test_database_rejects_inconsistent_terms(self):
        self.proposal.delete()
        for payer, amount in (('sender', None), ('recipient', 0), ('sender', -1), ('none', 10), ('invalid', 10)):
            with self.subTest(payer=payer, amount=amount):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    SwapRequest.objects.create(
                        sender=self.viewer, recipient=self.owner,
                        offered_item=self.own_item, requested_item=self.item,
                        top_up_payer=payer, top_up_amount=amount,
                    )


class SwapIncomingCountTests(SwapTestBase):
    def setUp(self):
        self.client.force_login(self.viewer)
        self.incoming = SwapRequest.objects.create(
            sender=self.owner, recipient=self.viewer,
            offered_item=self.items[Clothing.Status.TOP_UP], requested_item=self.own_item,
        )
        SwapRequest.objects.create(
            sender=self.viewer, recipient=self.owner,
            offered_item=self.own_item, requested_item=self.items[Clothing.Status.BARTER],
        )
        self.interest = Interest.objects.create(user=self.viewer, item=self.items[Clothing.Status.TOP_UP])

    def test_badge_counts_only_own_pending_incoming_on_all_swap_pages(self):
        SwapRequest.objects.create(
            sender=self.owner, recipient=self.viewer,
            offered_item=self.items[Clothing.Status.BARTER], requested_item=self.own_item,
            status=SwapRequest.Status.DECLINED,
        )
        pages = [reverse(name) for name in (
            'swap:index', 'swap:interested', 'swap:requests_incoming', 'swap:requests_outgoing',
        )] + [reverse('swap:propose', args=[self.interest.pk])]
        for url in pages:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.context['pending_incoming_count'], 1)
                self.assertContains(response, 'aria-label="1 requests awaiting your response"')
        self.assertContains(self.client.get(reverse('swap:requests_incoming')), 'Incoming (1)')

    def test_reading_does_not_clear_badge_but_accepting_or_declining_does(self):
        for action in ('accept', 'decline'):
            with self.subTest(action=action):
                SwapRequest.objects.filter(pk=self.incoming.pk).update(status=SwapRequest.Status.PENDING)
                for _ in range(2):
                    self.assertEqual(self.client.get(reverse('swap:requests_incoming')).context['pending_incoming_count'], 1)
                self.client.post(reverse('swap:update_request_status', args=[self.incoming.pk, action]))
                response = self.client.get(reverse('swap:index'))
                self.assertEqual(response.context['pending_incoming_count'], 0)
                self.assertNotContains(response, 'class="swap-request-count"')

    def test_sender_cancellation_removes_count_and_other_users_cannot_see_it(self):
        self.client.force_login(self.owner)
        self.client.post(reverse('swap:update_request_status', args=[self.incoming.pk, 'cancel']))
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(reverse('swap:index')).context['pending_incoming_count'], 0)
        outsider = get_user_model().objects.create_user(username='badge_outsider')
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(reverse('swap:index')).context['pending_incoming_count'], 0)


class SwapChatIntegrationTests(SwapTestBase):
    def setUp(self):
        self.item = self.items[Clothing.Status.BARTER]
        self.proposal = SwapRequest.objects.create(
            sender=self.viewer, recipient=self.owner,
            offered_item=self.own_item, requested_item=self.item,
        )
        self.client.force_login(self.viewer)

    def chat_form(self, page_url, partner):
        action = reverse('swap:open_chat', args=[self.proposal.pk])

        class ChatFormParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.in_form = False
                self.found = False
                self.fields = {}

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == 'form':
                    self.in_form = attrs.get('action') == action and attrs.get('method') == 'post'
                    self.found |= self.in_form
                if self.in_form and tag == 'input' and attrs.get('name'):
                    self.fields[attrs['name']] = attrs.get('value', '')

            def handle_endtag(self, tag):
                if tag == 'form':
                    self.in_form = False

        response = self.client.get(page_url)
        self.assertEqual(response.status_code, 200)
        parser = ChatFormParser()
        parser.feed(response.content.decode())
        self.assertTrue(parser.found)
        self.assertIn('csrfmiddlewaretoken', parser.fields)
        return action, parser.fields

    def test_both_request_lists_open_the_same_chat_with_item_context(self):
        for user, partner, page in (
            (self.viewer, self.owner, 'swap:requests_outgoing'),
            (self.owner, self.viewer, 'swap:requests_incoming'),
        ):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                action, fields = self.chat_form(reverse(page), partner)
                self.assertNotIn('item_id', fields)
                self.assertNotIn('item_name', fields)
                response = self.client.post(action, fields)
                conversation = Conversation.objects.get()
                self.assertRedirects(response, reverse('chat:room', args=[conversation.pk]))
                self.assertTrue(conversation.has_participant(self.viewer))
                self.assertTrue(conversation.has_participant(self.owner))
                self.assertEqual(conversation.item_id, self.item.pk)
                self.assertEqual(conversation.item_name, self.item.name)
        self.assertEqual(Message.objects.count(), 1)
        self.assertEqual(Message.objects.get().swap_request_id, self.proposal.pk)
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, SwapRequest.Status.PENDING)

    def test_existing_conversation_and_messages_are_preserved(self):
        conversation = Conversation.objects.create(user1=self.owner, user2=self.viewer)
        message = Message.objects.create(conversation=conversation, sender=self.owner, content='Hello!')
        action, fields = self.chat_form(reverse('swap:requests_outgoing'), self.owner)
        for _ in range(2):
            self.assertRedirects(self.client.post(action, fields), reverse('chat:room', args=[conversation.pk]))
        self.assertEqual(Conversation.objects.count(), 1)
        self.assertEqual(list(conversation.messages.filter(message_type=Message.MessageType.TEXT)), [message])
        self.assertEqual(conversation.messages.filter(swap_request=self.proposal).count(), 1)

    def test_participants_can_exchange_messages_and_outsiders_cannot_read_or_send(self):
        action, fields = self.chat_form(reverse('swap:requests_outgoing'), self.owner)
        self.client.post(action, fields)
        conversation = Conversation.objects.get()
        send_url = reverse('chat:send', args=[conversation.pk])
        messages_url = reverse('chat:messages', args=[conversation.pk])
        self.assertEqual(self.client.post(send_url, {'content': 'Is the jacket still available?'}).status_code, 200)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(messages_url), 'Is the jacket still available?')
        self.assertEqual(self.client.post(send_url, {'content': 'Yes, it is.'}).status_code, 200)
        self.client.force_login(self.viewer)
        self.assertContains(self.client.get(messages_url), 'Yes, it is.')
        outsider = get_user_model().objects.create_user(username='chat_outsider')
        self.client.force_login(outsider)
        for url in (messages_url, reverse('chat:room', args=[conversation.pk])):
            self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(send_url, {'content': 'Uninvited'}).status_code, 404)
        self.assertEqual(self.client.post(action).status_code, 404)
        self.assertEqual(conversation.messages.count(), 3)
        response = self.client.get(reverse('swap:requests_incoming'))
        self.assertNotContains(response, f'action="{action}"')

    def test_unavailable_or_deleted_item_is_not_sent_as_chat_context(self):
        Clothing.objects.filter(pk=self.item.pk).update(status=Clothing.Status.PERSONAL)
        action, fields = self.chat_form(reverse('swap:requests_outgoing'), self.owner)
        self.assertNotIn('item_id', fields)
        self.assertNotIn('item_name', fields)
        self.client.post(action, fields)
        conversation = Conversation.objects.get()
        self.assertIsNone(conversation.item_id)
        self.assertEqual(conversation.item_name, '')
        Clothing.objects.filter(pk=self.item.pk).update(photo='')
        self.item.delete()
        action, fields = self.chat_form(reverse('swap:requests_outgoing'), self.owner)
        self.assertNotIn('item_name', fields)
        self.assertRedirects(self.client.post(action, fields), reverse('chat:room', args=[conversation.pk]))

    def test_chat_handoff_requires_login_post_and_csrf(self):
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.viewer)
        action, fields = self.chat_form(reverse('swap:requests_outgoing'), self.owner)
        self.assertEqual(self.client.get(action).status_code, 405)
        self.assertEqual(self.client.post(action, {}).status_code, 403)
        self.assertFalse(Conversation.objects.exists())
        self.assertEqual(self.client.post(action, fields).status_code, 302)
        conversation = Conversation.objects.get()
        send_url = reverse('chat:send', args=[conversation.pk])
        self.assertEqual(self.client.post(send_url, {'content': 'Hello'}).status_code, 403)
        self.assertEqual(self.client.post(send_url, {
            'content': 'Hello', 'csrfmiddlewaretoken': fields['csrfmiddlewaretoken'],
        }).status_code, 200)
        self.client.logout()
        self.assertEqual(self.client.get(reverse('chat:room', args=[conversation.pk])).status_code, 302)
        self.assertEqual(Client().post(action, fields).status_code, 302)

    def test_swap_navigation_does_not_have_a_separate_messages_shortcut(self):
        response = self.client.get(reverse('swap:index'))
        self.assertNotContains(response, '>Messages</a>')


class SwapIntegrationTests(SwapTestBase):
    def setUp(self):
        self.item = self.items[Clothing.Status.BARTER]
        self.client.force_login(self.viewer)

    def send_request(self, item=None):
        response = self.client.post(reverse('swap:save_interest', args=[(item or self.item).pk]))
        self.assertEqual(response.status_code, 200)
        return SwapRequest.objects.get(pk=response.json()['request_id'])

    def test_card_renders_for_both_participants_and_chat_counter_link_works(self):
        proposal = self.send_request()
        card = Message.objects.get(swap_request=proposal)
        self.assertEqual(card.sender_id, self.viewer.pk)
        for user in (self.viewer, self.owner):
            self.client.force_login(user)
            response = self.client.get(reverse('chat:room', args=[card.conversation_id]))
            self.assertContains(response, self.item.name)
        response = self.client.get(reverse('chat:messages', args=[card.conversation_id]))
        self.assertContains(response, reverse('swap:choose_counter', args=[proposal.pk]))
        self.assertEqual(self.client.get(reverse('swap:choose_counter', args=[proposal.pk])).status_code, 200)
        self.assertEqual(self.client.post(reverse('swap:decline', args=[proposal.pk])).status_code, 302)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, SwapRequest.Status.DECLINED)

    def test_distinct_requests_reuse_pair_chat_but_have_distinct_cards(self):
        first = self.send_request()
        second = self.send_request(self.items[Clothing.Status.TOP_UP])
        self.assertEqual(Conversation.objects.count(), 1)
        self.assertCountEqual(Message.objects.values_list('swap_request_id', flat=True), [first.pk, second.pk])

    def test_failed_card_creation_rolls_back_interest_and_request(self):
        with patch('swap.views.ensure_swap_card', side_effect=RuntimeError('Chat unavailable')):
            with self.assertRaises(RuntimeError):
                self.client.post(reverse('swap:save_interest', args=[self.item.pk]))
        self.assertFalse(SwapRequest.objects.exists())
        self.assertFalse(Interest.objects.exists())
        self.assertFalse(Conversation.objects.exists())

    def test_block_in_either_direction_prevents_requests(self):
        for blocker, blocked in ((self.owner, self.viewer), (self.viewer, self.owner)):
            block = Block.objects.create(blocker=blocker, blocked=blocked)
            self.assertEqual(self.client.post(reverse('swap:save_interest', args=[self.item.pk])).status_code, 403)
            self.assertFalse(SwapRequest.objects.exists())
            self.assertFalse(Message.objects.exists())
            block.delete()

    def test_new_block_prevents_counter_and_chat_but_allows_cancellation_without_messages(self):
        proposal = self.send_request()
        Block.objects.create(blocker=self.owner, blocked=self.viewer)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(reverse('swap:choose_counter', args=[proposal.pk]), {'offered_item': self.own_item.pk}).status_code, 403)
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.post(reverse('swap:open_chat', args=[proposal.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('swap:cancel', args=[proposal.pk])).status_code, 302)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, SwapRequest.Status.CANCELLED)
        self.assertEqual(Message.objects.count(), 1)

    def test_forged_chat_item_context_is_ignored(self):
        proposal = self.send_request()
        self.client.post(reverse('swap:open_chat', args=[proposal.pk]), {
            'item_id': self.own_item.pk, 'item_name': 'Forged item', 'recipient': self.viewer.pk,
        })
        conversation = Conversation.objects.get()
        self.assertEqual(conversation.item_id, self.item.pk)
        self.assertEqual(conversation.item_name, self.item.name)

    def test_complete_exchange_updates_shared_clothing_chat_and_profile(self):
        from feed.models import OutfitPost

        post = OutfitPost.objects.create(author=self.owner, image='outfits/test.jpg', caption='Shared clothing')
        post.clothes.add(self.item)
        self.assertContains(self.client.get(reverse('feed:index'), {'offer': 'barter'}), 'Shared clothing')
        proposal = self.send_request()
        self.client.force_login(self.owner)
        counter_url = reverse('swap:choose_counter', args=[proposal.pk])
        for _ in range(2):
            self.assertEqual(self.client.post(counter_url, {'offered_item': self.own_item.pk}).status_code, 302)
        self.assertEqual(Message.objects.count(), 2)
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.post(reverse('swap:agree', args=[proposal.pk])).status_code, 302)
        self.client.post(reverse('swap:update_request_status', args=[proposal.pk, 'start']))
        self.client.post(reverse('swap:complete', args=[proposal.pk]))
        message_count = Message.objects.count()
        self.client.post(reverse('swap:complete', args=[proposal.pk]))
        self.assertEqual(Message.objects.count(), message_count)
        self.client.force_login(self.owner)
        self.client.post(reverse('swap:complete', args=[proposal.pk]))
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, SwapRequest.Status.COMPLETED)
        self.assertEqual(Message.objects.filter(message_type=Message.MessageType.SWAP).count(), 1)
        for piece in (self.item, self.own_item):
            piece.refresh_from_db()
            self.assertEqual(piece.status, Clothing.Status.SWAPPED)
        self.assertNotContains(self.client.get(reverse('feed:index'), {'offer': 'barter'}), 'Shared clothing')
        closet = self.client.get(reverse('closet:index'), {'status': Clothing.Status.SWAPPED})
        self.assertContains(closet, self.item.name)
        self.assertContains(self.client.get(reverse('swap:requests_incoming')), 'Leave a review')
        review_url = reverse('swap:review', args=[proposal.pk])
        self.assertEqual(self.client.post(review_url, {'rating': '5', 'komentar': 'Great exchange!'}).status_code, 302)
        self.assertEqual(self.viewer.get_rata_rata_rating(), 5)
        self.assertContains(self.client.get(reverse('public_profile', args=[self.viewer.username])), 'Great exchange!')
        self.assertContains(self.client.get(reverse('swap:requests_incoming')), 'Review submitted')


class SwapReviewTests(SwapTestBase):
    def setUp(self):
        self.proposal = SwapRequest.objects.create(
            sender=self.viewer, recipient=self.owner, requested_item=self.items[Clothing.Status.BARTER],
            offered_item=self.own_item, status=SwapRequest.Status.COMPLETED,
        )
        self.url = reverse('swap:review', args=[self.proposal.pk])
        self.client.force_login(self.viewer)

    def test_review_form_renders_and_get_does_not_create_review(self):
        self.assertContains(self.client.get(self.url), 'Submit review')
        self.assertFalse(Review.objects.exists())

    def test_only_completed_participants_can_review(self):
        for status in SwapRequest.Status.values:
            if status == SwapRequest.Status.COMPLETED:
                continue
            SwapRequest.objects.filter(pk=self.proposal.pk).update(status=status)
            self.assertEqual(self.client.get(self.url).status_code, 403)
            self.assertEqual(self.client.post(self.url, {'rating': '5'}).status_code, 403)
        outsider = get_user_model().objects.create_user(username='review_outsider')
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.url, {'rating': '5'}).status_code, 404)
        self.assertFalse(Review.objects.exists())

    def test_both_participants_review_once_with_server_bound_identities(self):
        for user, partner in ((self.viewer, self.owner), (self.owner, self.viewer)):
            self.client.force_login(user)
            data = {'rating': '4', 'komentar': 'Lovely swap', 'pemberi_review': partner.pk, 'penerima_review': user.pk, 'swap_request': '999999'}
            self.assertEqual(self.client.post(self.url, data).status_code, 302)
            self.assertEqual(self.client.post(self.url, {**data, 'rating': '1'}).status_code, 302)
            link = SwapReview.objects.get(swap_request=self.proposal, reviewer=user)
            self.assertEqual(link.review.pemberi_review, user)
            self.assertEqual(link.review.penerima_review, partner)
            self.assertEqual(link.review.rating, Decimal('4'))
            self.assertEqual(link.review.swap_request_id, self.proposal.pk)
            self.assertEqual(self.proposal.reviews.get(pemberi_review=user), link.review)
        self.assertEqual(Review.objects.count(), 2)

    def test_rating_must_be_one_to_five_and_comment_is_optional(self):
        for rating in ('', '0', '6', '-1', '4.5', 'abc'):
            response = self.client.post(self.url, {'rating': rating})
            self.assertEqual(response.status_code, 400)
            self.assertIn('rating', response.context['form'].errors)
            self.assertFalse(Review.objects.exists())
        self.assertEqual(self.client.post(self.url, {'rating': '5'}).status_code, 302)
        self.assertEqual(Review.objects.get().rating, Decimal('5'))

    def test_later_completed_swap_can_be_reviewed_again(self):
        self.client.post(self.url, {'rating': '4'})
        later = SwapRequest.objects.create(sender=self.viewer, recipient=self.owner, status=SwapRequest.Status.COMPLETED)
        self.assertEqual(self.client.post(reverse('swap:review', args=[later.pk]), {'rating': '2'}).status_code, 302)
        self.assertEqual(self.owner.get_rata_rata_rating(), 3)
        self.assertEqual(SwapReview.objects.count(), 2)

    def test_review_requires_login_and_csrf(self):
        browser = Client(enforce_csrf_checks=True)
        self.assertEqual(browser.get(self.url).status_code, 302)
        browser.force_login(self.viewer)
        self.assertEqual(browser.post(self.url, {'rating': '5'}).status_code, 403)
        browser.get(self.url)
        self.assertEqual(browser.post(self.url, {
            'rating': '5', 'csrfmiddlewaretoken': browser.cookies['csrftoken'].value,
        }).status_code, 302)

    def test_failed_link_creation_rolls_back_accounts_review(self):
        with patch('swap.views.SwapReview.objects.create', side_effect=RuntimeError('Write failed')):
            with self.assertRaises(RuntimeError):
                self.client.post(self.url, {'rating': '5'})
        self.assertFalse(Review.objects.exists())
        self.assertFalse(SwapReview.objects.exists())

    def test_deleting_profile_review_does_not_allow_second_submission(self):
        self.client.post(self.url, {'rating': '5'})
        Review.objects.get().delete()
        self.assertEqual(self.client.post(self.url, {'rating': '1'}).status_code, 302)
        self.assertFalse(Review.objects.exists())
        self.assertEqual(SwapReview.objects.count(), 1)

    def test_profile_review_is_recognized_by_swap_and_cannot_be_submitted_twice(self):
        self.client.post(reverse('add_review', args=[self.owner.username]), {'rating': '4', 'komentar': 'From profile'})
        review = Review.objects.get()
        self.assertEqual(review.swap_request_id, self.proposal.pk)
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertEqual(self.client.post(self.url, {'rating': '1'}).status_code, 302)
        self.assertEqual(Review.objects.count(), 1)
        self.assertContains(self.client.get(reverse('swap:requests_outgoing')), 'Review submitted')

    def test_swap_review_prevents_duplicate_through_profile(self):
        self.client.post(self.url, {'rating': '5', 'komentar': 'From swap'})
        self.client.post(reverse('add_review', args=[self.owner.username]), {'rating': '1'})
        self.assertEqual(Review.objects.count(), 1)
        self.assertEqual(Review.objects.get().rating, Decimal('5'))
        self.assertContains(self.client.get(reverse('public_profile', args=[self.owner.username])), 'From swap')

    def test_profile_submission_between_validation_and_save_is_handled(self):
        from accounts.forms import ReviewForm

        original_validation = ReviewForm.is_valid

        def submit_from_profile(form):
            valid = original_validation(form)
            Review.objects.create(
                pemberi_review=self.viewer, penerima_review=self.owner,
                swap_request=self.proposal, rating=4,
            )
            return valid

        with patch('swap.views.ReviewForm.is_valid', new=submit_from_profile):
            self.assertEqual(self.client.post(self.url, {'rating': '5'}).status_code, 302)
        self.assertEqual(Review.objects.count(), 1)
        self.assertEqual(Review.objects.get().rating, Decimal('4'))
        self.assertFalse(SwapReview.objects.exists())


class SwapReviewMigrationTests(SwapTestBase):
    def setUp(self):
        from importlib import import_module

        self.migration = import_module('swap.migrations.0010_align_accounts_reviews')
        self.proposal = SwapRequest.objects.create(sender=self.viewer, recipient=self.owner, status='completed')
        self.review = Review.objects.create(pemberi_review=self.viewer, penerima_review=self.owner, rating=5, komentar='Old review')
        self.link = SwapReview.objects.create(swap_request=self.proposal, reviewer=self.viewer, review=self.review)

    def migrate_reviews(self):
        from django.apps import apps
        from types import SimpleNamespace

        with transaction.atomic():
            self.migration.link_existing_reviews(apps, SimpleNamespace(connection=connection))

    def test_existing_reviews_keep_identity_content_and_rating(self):
        self.migrate_reviews()
        self.migrate_reviews()
        self.review.refresh_from_db()
        self.assertEqual(self.review.swap_request_id, self.proposal.pk)
        self.assertEqual(self.review.komentar, 'Old review')
        self.assertEqual(self.review.rating, Decimal('5'))
        self.assertEqual(Review.objects.count(), 1)
        self.assertEqual(self.proposal.reviews.get().pk, self.link.review_id)

    def test_removed_review_is_not_recreated(self):
        self.review.delete()
        self.migrate_reviews()
        self.assertFalse(Review.objects.exists())
        self.assertEqual(SwapReview.objects.count(), 1)

    def test_conflicting_review_stops_migration_without_overwriting_either_review(self):
        other = Review.objects.create(
            pemberi_review=self.viewer, penerima_review=self.owner, swap_request=self.proposal, rating=3,
        )
        with self.assertRaisesRegex(RuntimeError, 'needs reconciliation'):
            self.migrate_reviews()
        self.review.refresh_from_db()
        other.refresh_from_db()
        self.assertIsNone(self.review.swap_request_id)
        self.assertEqual(other.rating, Decimal('3'))
        self.assertEqual(Review.objects.count(), 2)

    def test_invalid_participant_does_not_gain_a_transaction_link(self):
        outsider = get_user_model().objects.create_user(username='legacy_review_outsider')
        Review.objects.filter(pk=self.review.pk).update(penerima_review=outsider)
        with self.assertRaisesRegex(RuntimeError, 'needs reconciliation'):
            self.migrate_reviews()
        self.review.refresh_from_db()
        self.assertIsNone(self.review.swap_request_id)


class SwapCatalogAPITests(SwapTestBase):
    def setUp(self):
        from rest_framework.test import APIClient
        self.api = APIClient(enforce_csrf_checks=True)
        self.api.force_login(self.viewer)
        self.items_url = '/swap/api/items/'
        self.create_url = '/swap/api/requests/'

    def send_request(self, item):
        return self.api.post(self.create_url, {'requested_item': item.pk}, format='json')

    def test_guests_cannot_list_or_create(self):
        self.api.logout()
        self.assertIn(self.api.get(self.items_url).status_code, [401, 403])
        self.assertIn(self.send_request(self.items[Clothing.Status.BARTER]).status_code, [401, 403])
        self.assertFalse(SwapRequest.objects.exists())

    def test_catalog_only_includes_available_other_users_pieces(self):
        response = self.api.get(self.items_url)
        self.assertEqual(response.status_code, 200)
        self.assertCountEqual([item['id'] for item in response.data], [
            self.items[Clothing.Status.BARTER].pk,
            self.items[Clothing.Status.TOP_UP].pk,
        ])
        self.assertEqual(response.data[0]['owner'], self.owner.username)

    def test_create_reuses_web_logic_and_creates_chat_card(self):
        response = self.send_request(self.items[Clothing.Status.BARTER])
        self.assertEqual(response.status_code, 201)
        proposal = SwapRequest.objects.get()
        self.assertEqual(proposal.sender, self.viewer)
        self.assertEqual(proposal.recipient, self.owner)
        self.assertEqual(proposal.status, SwapRequest.Status.PENDING)
        self.assertTrue(Interest.objects.filter(user=self.viewer, item=proposal.requested_item).exists())
        self.assertTrue(Message.objects.filter(swap_request=proposal).exists())

    def test_duplicate_request_returns_existing_proposal(self):
        first = self.send_request(self.items[Clothing.Status.BARTER])
        second = self.send_request(self.items[Clothing.Status.BARTER])
        self.assertEqual(second.status_code, 200)
        self.assertFalse(second.data['created'])
        self.assertEqual(first.data['request']['id'], second.data['request']['id'])
        self.assertEqual(SwapRequest.objects.count(), 1)

    def test_own_private_and_missing_items_are_rejected(self):
        for item in [self.own_item, self.items[Clothing.Status.PERSONAL], self.items[Clothing.Status.SWAPPED]]:
            with self.subTest(item=item.pk):
                self.assertEqual(self.send_request(item).status_code, 400)
        self.assertEqual(self.api.post(self.create_url, {'requested_item': 999999}, format='json').status_code, 400)
        self.assertFalse(SwapRequest.objects.exists())

    def test_invalid_payload_is_rejected(self):
        for payload in [{}, {'requested_item': 'abc'}, {'requested_item': -1}]:
            self.assertEqual(self.api.post(self.create_url, payload, format='json').status_code, 400)

    def test_blocking_in_either_direction_hides_and_prevents_requests(self):
        for blocker, blocked in [(self.viewer, self.owner), (self.owner, self.viewer)]:
            block = Block.objects.create(blocker=blocker, blocked=blocked)
            self.assertEqual(self.api.get(self.items_url).data, [])
            self.assertEqual(self.send_request(self.items[Clothing.Status.BARTER]).status_code, 403)
            block.delete()
        self.assertFalse(SwapRequest.objects.exists())

    def test_reserved_piece_is_hidden_and_cannot_be_requested(self):
        third = get_user_model().objects.create_user(username='swap_third')
        SwapRequest.objects.create(
            sender=third, recipient=self.owner,
            requested_item=self.items[Clothing.Status.BARTER],
            status=SwapRequest.Status.ACCEPTED,
        )
        ids = [item['id'] for item in self.api.get(self.items_url).data]
        self.assertNotIn(self.items[Clothing.Status.BARTER].pk, ids)
        self.assertEqual(self.send_request(self.items[Clothing.Status.BARTER]).status_code, 400)



class SwapCounterOfferAPITests(SwapTestBase):
    def setUp(self):
        from rest_framework.test import APIClient
        from swap.views import _send_request
        self.proposal, _ = _send_request(self.viewer, self.items[Clothing.Status.BARTER].pk)
        self.api = APIClient(enforce_csrf_checks=True)
        self.api.force_login(self.owner)
        self.url = f'/swap/api/requests/{self.proposal.pk}/counter/'

    def submit(self, **terms):
        return self.api.post(self.url, {'offered_item': self.own_item.pk, **terms}, format='json')

    def test_recipient_sees_only_available_sender_items(self):
        Clothing.objects.create(owner=self.viewer, name='Private', status='personal', photo='private.jpg')
        response = self.api.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item['id'] for item in response.data['items']], [self.own_item.pk])
        self.assertEqual(response.data['requested_item']['id'], self.proposal.requested_item_id)
        self.assertEqual(response.data['sender_username'], self.viewer.username)

    def test_only_recipient_can_read_or_submit(self):
        stranger = get_user_model().objects.create_user(username='counter_stranger')
        for user in [self.viewer, stranger]:
            self.api.force_login(user)
            self.assertEqual(self.api.get(self.url).status_code, 404)
            self.assertEqual(self.submit().status_code, 404)
        self.api.logout()
        self.assertIn(self.api.get(self.url).status_code, [401, 403])
        self.assertIn(self.submit().status_code, [401, 403])

    def test_offer_updates_shared_swap_and_chat_without_csrf_token(self):
        response = self.submit()
        self.assertEqual(response.status_code, 200)
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, 'countered')
        self.assertEqual(self.proposal.offered_item, self.own_item)
        self.assertIsNotNone(self.proposal.countered_at)
        self.assertEqual(Message.objects.filter(swap_request=self.proposal).count(), 1)
        self.assertTrue(Message.objects.filter(content__contains='proposed My own shirt').exists())
        self.client.force_login(self.viewer)
        response = self.client.get(reverse('swap:requests_outgoing'))
        self.assertContains(response, self.own_item.name)

    def test_retry_cannot_overwrite_offer(self):
        self.assertEqual(self.submit().status_code, 200)
        for status in ['countered', 'accepted', 'in_progress', 'declined', 'cancelled', 'completed']:
            SwapRequest.objects.filter(pk=self.proposal.pk).update(status=status)
            self.assertEqual(self.api.get(self.url).status_code, 409)
            self.assertEqual(self.submit(top_up_payer='recipient', top_up_amount=50000).status_code, 409)
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.top_up_payer, 'none')

    def test_blocking_in_either_direction_prevents_counter_offer(self):
        for blocker, blocked in [(self.viewer, self.owner), (self.owner, self.viewer)]:
            block = Block.objects.create(blocker=blocker, blocked=blocked)
            self.assertEqual(self.api.get(self.url).status_code, 403)
            self.assertEqual(self.submit().status_code, 403)
            block.delete()

    def test_wrong_owner_private_and_nonexistent_offers_are_rejected(self):
        private = Clothing.objects.create(owner=self.viewer, name='Private', status='personal', photo='private.jpg')
        for item_id in [self.proposal.requested_item_id, private.pk, 999999, 'abc', None]:
            self.assertEqual(self.submit(offered_item=item_id).status_code, 400)
        self.assertEqual(self.api.post(self.url, {}, format='json').status_code, 400)

    def test_reserved_sender_item_is_hidden_and_rejected(self):
        other = get_user_model().objects.create_user(username='reservation_owner')
        SwapRequest.objects.create(sender=other, recipient=self.viewer, requested_item=self.own_item, status='accepted')
        self.assertEqual(self.api.get(self.url).data['items'], [])
        self.assertEqual(self.submit().status_code, 400)

    def test_requested_item_must_remain_available(self):
        self.items[Clothing.Status.BARTER].status = Clothing.Status.PERSONAL
        self.items[Clothing.Status.BARTER].save(update_fields=['status'])
        self.assertEqual(self.api.get(self.url).status_code, 400)
        self.assertEqual(self.submit().status_code, 400)
        self.items[Clothing.Status.BARTER].delete()
        self.assertEqual(self.api.get(self.url).status_code, 400)
        self.assertEqual(self.submit().status_code, 400)

    def test_reserved_requested_item_is_rejected(self):
        other = get_user_model().objects.create_user(username='reservation_sender')
        SwapRequest.objects.create(sender=other, recipient=self.owner, requested_item=self.proposal.requested_item, status='accepted')
        self.assertEqual(self.api.get(self.url).status_code, 400)
        self.assertEqual(self.submit().status_code, 400)

    def test_top_up_terms_are_validated(self):
        self.assertEqual(self.submit(top_up_payer='sender', top_up_amount=50000).status_code, 400)
        self.own_item.status = Clothing.Status.TOP_UP
        self.own_item.save(update_fields=['status'])
        for payer, amount in [('sender', None), ('sender', 0), ('sender', '1.5'), ('none', 1000), ('outsider', 1000)]:
            self.assertEqual(self.submit(top_up_payer=payer, top_up_amount=amount).status_code, 400)
        for payer in ['sender', 'recipient']:
            self.assertEqual(self.submit(top_up_payer=payer, top_up_amount='50000').status_code, 200)
            self.proposal.refresh_from_db()
            self.assertEqual(self.proposal.top_up_payer, payer)
            self.assertEqual(self.proposal.top_up_amount, Decimal('50000'))
            SwapRequest.objects.filter(pk=self.proposal.pk).update(status='pending')

    def test_chat_failure_rolls_back_counter_offer(self):
        with patch('swap.views._sync_swap_chat', side_effect=RuntimeError('Chat unavailable')):
            with self.assertRaises(RuntimeError):
                self.submit()
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, 'pending')
        self.assertIsNone(self.proposal.offered_item)


class SwapRequestDetailAPITests(SwapTestBase):
    def setUp(self):
        from rest_framework.test import APIClient
        self.api = APIClient()
        self.proposal = SwapRequest.objects.create(
            sender=self.viewer, recipient=self.owner,
            requested_item=self.items[Clothing.Status.BARTER],
            offered_item=self.own_item,
        )

    def test_both_directions_include_names_and_item_details_without_changing_ids(self):
        for user, direction in [(self.viewer, 'outgoing'), (self.owner, 'incoming')]:
            self.api.force_login(user)
            response = self.api.get(f'/swap/api/requests/{direction}/')
            self.assertEqual(response.status_code, 200)
            data = response.data[0]
            self.assertEqual(data['sender'], self.viewer.pk)
            self.assertEqual(data['recipient'], self.owner.pk)
            self.assertEqual(data['sender_username'], self.viewer.username)
            self.assertEqual(data['recipient_username'], self.owner.username)
            for field, item in [('requested_item', self.proposal.requested_item), ('offered_item', self.own_item)]:
                self.assertEqual(data[field], item.pk)
                detail = data[f'{field}_detail']
                self.assertEqual(detail['id'], item.pk)
                self.assertEqual(detail['name'], item.name)
                self.assertEqual(detail['owner'], item.owner.username)
                self.assertTrue(detail['photo'].startswith(('http://', 'https://')))
                self.assertEqual(detail['size'], item.size)

    def test_unselected_or_deleted_items_have_null_details(self):
        self.api.force_login(self.viewer)
        self.proposal.offered_item = None
        self.proposal.save(update_fields=['offered_item'])
        self.proposal.requested_item.delete()
        data = self.api.get('/swap/api/requests/outgoing/').data[0]
        for field in ['requested_item', 'offered_item']:
            self.assertIsNone(data[field])
            self.assertIsNone(data[f'{field}_detail'])

    def test_missing_photo_is_null(self):
        self.api.force_login(self.viewer)
        self.own_item.photo = ''
        self.own_item.save(update_fields=['photo'])
        data = self.api.get('/swap/api/requests/outgoing/').data[0]
        self.assertIsNone(data['offered_item_detail']['photo'])

    def test_details_are_not_exposed_to_an_unrelated_user(self):
        outsider = get_user_model().objects.create_user(username='detail_outsider')
        self.api.force_login(outsider)
        for direction in ['incoming', 'outgoing']:
            response = self.api.get(f'/swap/api/requests/{direction}/')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, [])

    def test_terms_show_the_correct_payer_payee_and_amount(self):
        self.api.force_login(self.viewer)
        for payer in ['none', 'sender', 'recipient']:
            self.proposal.top_up_payer = payer
            self.proposal.top_up_amount = None if payer == 'none' else Decimal('50000')
            self.proposal.save(update_fields=['top_up_payer', 'top_up_amount'])
            for user, direction in [(self.viewer, 'outgoing'), (self.owner, 'incoming')]:
                self.api.force_login(user)
                data = self.api.get(f'/swap/api/requests/{direction}/').data[0]
                if payer == 'none':
                    expected = 'No top-up. Pieces only.'
                elif payer == 'sender':
                    expected = f'{self.viewer.username} pays Rp 50.000 to {self.owner.username}.'
                else:
                    expected = f'{self.owner.username} pays Rp 50.000 to {self.viewer.username}.'
                self.assertEqual(data['top_up_summary'], expected)
                self.assertTrue(data['created_at'])


class SwapMobileAPITests(SwapTestBase):
    def setUp(self):
        self.proposal = SwapRequest.objects.create(
            sender=self.viewer, recipient=self.owner,
            offered_item=self.own_item,
            requested_item=self.items[Clothing.Status.BARTER],
            status=SwapRequest.Status.COUNTERED,
        )

    def action(self, user, action):
        self.client.force_login(user)
        return self.client.post(
            reverse('swap:api_swap_action', args=[self.proposal.pk, action]),
            data='{}', content_type='application/json',
        )

    def test_guest_cannot_act(self):
        response = self.client.post(reverse('swap:api_swap_action', args=[self.proposal.pk, 'accept']))
        self.assertIn(response.status_code, (401, 403))

    def test_only_sender_can_accept_counter_offer(self):
        self.assertEqual(self.action(self.owner, 'accept').status_code, 404)
        response = self.action(self.viewer, 'accept')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['request']['status'], 'accepted')

    def test_nonparticipant_cannot_act_or_review(self):
        stranger = get_user_model().objects.create_user(username='mobile_stranger')
        self.assertEqual(self.action(stranger, 'cancel').status_code, 404)
        self.client.force_login(stranger)
        self.assertEqual(self.client.post(reverse('swap:api_swap_review', args=[self.proposal.pk]),
            {'rating': '5', 'komentar': 'Good swap.'}).status_code, 404)

    def test_full_exchange_requires_both_confirmations(self):
        self.action(self.viewer, 'accept')
        self.assertEqual(self.action(self.owner, 'start').json()['request']['status'], 'in_progress')
        first = self.action(self.viewer, 'complete').json()['request']
        self.assertEqual(first['status'], 'in_progress')
        self.assertIsNotNone(first['sender_confirmed_at'])
        final = self.action(self.owner, 'complete').json()['request']
        self.assertEqual(final['status'], 'completed')
        self.own_item.refresh_from_db()
        self.assertEqual(self.own_item.status, Clothing.Status.SWAPPED)

    def test_cancellation_needs_second_participant(self):
        self.action(self.viewer, 'accept')
        first = self.action(self.viewer, 'cancel').json()['request']
        self.assertEqual(first['status'], 'accepted')
        self.assertEqual(first['cancellation_requested_by'], self.viewer.pk)
        second = self.action(self.owner, 'cancel').json()['request']
        self.assertEqual(second['status'], 'cancelled')

    def test_keep_dismisses_cancellation(self):
        self.action(self.viewer, 'accept')
        self.action(self.viewer, 'cancel')
        response = self.action(self.owner, 'keep').json()['request']
        self.assertEqual(response['status'], 'accepted')
        self.assertIsNone(response['cancellation_requested_by'])

    def test_unavailable_piece_returns_conflict(self):
        self.own_item.status = Clothing.Status.PERSONAL
        self.own_item.save(update_fields=['status'])
        self.assertEqual(self.action(self.viewer, 'accept').status_code, 409)
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, SwapRequest.Status.COUNTERED)

    def test_blocked_pair_cannot_accept(self):
        Block.objects.create(blocker=self.viewer, blocked=self.owner)
        self.assertEqual(self.action(self.viewer, 'accept').status_code, 403)

    def test_review_requires_completed_swap_and_valid_rating(self):
        self.client.force_login(self.viewer)
        url = reverse('swap:api_swap_review', args=[self.proposal.pk])
        self.assertEqual(self.client.post(url, {'rating': '5', 'komentar': 'Good.'}).status_code, 403)
        self.proposal.status = SwapRequest.Status.COMPLETED
        self.proposal.save(update_fields=['status'])
        self.assertEqual(self.client.post(url, {'rating': '6', 'komentar': 'Good.'}).status_code, 400)
        response = self.client.post(url, data='{"rating":"5","komentar":"Good swap."}', content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['request']['has_reviewed'])
        self.client.post(url, {'rating': '4', 'komentar': 'Second review.'})
        self.assertEqual(Review.objects.filter(swap_request=self.proposal, pemberi_review=self.viewer).count(), 1)

    def test_interest_list_is_private_and_remove_does_not_cancel_request(self):
        interest = Interest.objects.create(user=self.viewer, item=self.items[Clothing.Status.BARTER])
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse('swap:api_swap_interests')).json(), [])
        remove_url = reverse('swap:api_swap_interest_remove', args=[interest.pk])
        self.assertEqual(self.client.post(remove_url).status_code, 404)
        self.client.force_login(self.viewer)
        response = self.client.get(reverse('swap:api_swap_interests')).json()
        self.assertEqual(response[0]['item']['id'], interest.item_id)
        self.assertEqual(self.client.post(remove_url).status_code, 200)
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, SwapRequest.Status.COUNTERED)

    def test_both_participants_review_independently(self):
        self.proposal.status = SwapRequest.Status.COMPLETED
        self.proposal.save(update_fields=['status'])
        url = reverse('swap:api_swap_review', args=[self.proposal.pk])
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.post(url, {'rating': '5', 'komentar': 'Good exchange.'}).status_code, 200)
        self.client.force_login(self.owner)
        incoming = self.client.get(reverse('swap:api_swap_requests_incoming')).json()[0]
        self.assertFalse(incoming['has_reviewed'])
        response = self.client.post(url, {'rating': '4', 'komentar': 'Thanks for the swap.'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['request']['has_reviewed'])
        self.assertEqual(Review.objects.filter(swap_request=self.proposal).count(), 2)
        self.assertTrue(Review.objects.filter(swap_request=self.proposal,
            pemberi_review=self.owner, penerima_review=self.viewer).exists())
        self.assertTrue(Review.objects.filter(swap_request=self.proposal,
            pemberi_review=self.viewer, penerima_review=self.owner).exists())

    def test_pending_cancellation_blocks_completion_until_dismissed(self):
        self.action(self.viewer, 'accept')
        self.action(self.viewer, 'start')
        self.action(self.viewer, 'cancel')
        self.assertEqual(self.action(self.owner, 'complete').status_code, 409)
        self.proposal.refresh_from_db()
        self.assertIsNone(self.proposal.recipient_confirmed_at)
        self.action(self.owner, 'keep')
        self.assertEqual(self.action(self.owner, 'complete').status_code, 200)
        self.proposal.refresh_from_db()
        self.assertIsNotNone(self.proposal.recipient_confirmed_at)

    def test_repeating_cancellation_does_not_approve_own_request(self):
        self.action(self.viewer, 'accept')
        self.action(self.viewer, 'cancel')
        response = self.action(self.viewer, 'cancel').json()['request']
        self.assertEqual(response['status'], 'accepted')
        self.assertEqual(response['cancellation_requested_by'], self.viewer.pk)
        self.assertEqual(self.action(self.owner, 'cancel').json()['request']['status'], 'cancelled')
        from swap.availability import available_swap_items
        self.assertTrue(available_swap_items().filter(pk=self.own_item.pk).exists())
        self.assertTrue(available_swap_items().filter(pk=self.proposal.requested_item_id).exists())

    def test_repeated_receipt_confirmation_keeps_original_timestamp(self):
        self.action(self.viewer, 'accept')
        self.action(self.viewer, 'start')
        first = self.action(self.viewer, 'complete').json()['request']
        repeated = self.action(self.viewer, 'complete').json()['request']
        self.assertEqual(first['sender_confirmed_at'], repeated['sender_confirmed_at'])
        self.assertEqual(repeated['status'], 'in_progress')

    def test_unknown_action_is_rejected_without_changing_status(self):
        self.assertEqual(self.action(self.viewer, 'unknown').status_code, 400)
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, SwapRequest.Status.COUNTERED)

class SwapInterestDetailAPITests(SwapTestBase):
    def setUp(self):
        self.client.force_login(self.viewer)
        self.item = self.items[Clothing.Status.BARTER]
        self.interest = Interest.objects.create(user=self.viewer, item=self.item)
        self.url = reverse('swap:api_swap_interests')

    def test_saved_piece_exposes_description_and_availability(self):
        entry = self.client.get(self.url).json()[0]
        self.assertTrue(entry['available'])
        self.assertIsNone(entry['active_request_id'])
        self.assertEqual(entry['item']['description'], self.item.description)

    def test_only_own_active_request_is_exposed(self):
        other = get_user_model().objects.create_user(username='other_interested_user')
        SwapRequest.objects.create(sender=other, recipient=self.owner, requested_item=self.item)
        self.assertIsNone(self.client.get(self.url).json()[0]['active_request_id'])
        proposal = SwapRequest.objects.create(sender=self.viewer, recipient=self.owner,
            requested_item=self.item, status=SwapRequest.Status.COUNTERED)
        entry = self.client.get(self.url).json()[0]
        self.assertEqual(entry['active_request_id'], proposal.pk)
        self.assertEqual(entry['active_request_status'], 'countered')

    def test_reserved_piece_is_not_available(self):
        other = get_user_model().objects.create_user(username='reserved_piece_user')
        SwapRequest.objects.create(sender=other, recipient=self.owner,
            requested_item=self.item, offered_item=self.own_item, status=SwapRequest.Status.ACCEPTED)
        self.assertFalse(self.client.get(self.url).json()[0]['available'])

    def test_personal_and_swapped_saved_pieces_are_not_available(self):
        for status in (Clothing.Status.PERSONAL, Clothing.Status.SWAPPED):
            self.item.status = status
            self.item.save(update_fields=['status'])
            self.assertFalse(self.client.get(self.url).json()[0]['available'])

    def test_cancelled_request_does_not_prevent_new_request(self):
        SwapRequest.objects.create(sender=self.viewer, recipient=self.owner,
            requested_item=self.item, status=SwapRequest.Status.CANCELLED)
        entry = self.client.get(self.url).json()[0]
        self.assertTrue(entry['available'])
        self.assertIsNone(entry['active_request_id'])

class SwapInputSerializerTests(SwapTestBase):
    def setUp(self):
        self.proposal = SwapRequest.objects.create(
            sender=self.viewer, recipient=self.owner,
            requested_item=self.items[Clothing.Status.TOP_UP],
        )

    def test_test_class_names_are_unique(self):
        import ast
        from pathlib import Path
        tree = ast.parse(Path(__file__).read_text(encoding='utf-8'))
        names = [node.name for node in tree.body if isinstance(node, ast.ClassDef)]
        self.assertEqual(len(names), len(set(names)))

    def test_counter_serializer_uses_server_scoped_items_and_terms(self):
        from swap.api.serializers import CounterOfferInputSerializer
        serializer = CounterOfferInputSerializer(data={
            'offered_item': self.own_item.pk, 'top_up_payer': 'sender',
            'top_up_amount': '50000', 'sender': self.owner.pk, 'status': 'accepted',
        }, context={'proposal': self.proposal})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data['offered_item'], self.own_item)
        self.assertEqual(serializer.validated_data['top_up_amount'], Decimal('50000'))
        self.assertNotIn('sender', serializer.validated_data)
        self.assertNotIn('status', serializer.validated_data)

    def test_counter_serializer_rejects_invalid_ids_ownership_and_amounts(self):
        from swap.api.serializers import CounterOfferInputSerializer
        for data in [
            {}, {'offered_item': -1}, {'offered_item': True},
            {'offered_item': self.items[Clothing.Status.BARTER].pk},
            {'offered_item': self.own_item.pk, 'top_up_payer': 'sender'},
            {'offered_item': self.own_item.pk, 'top_up_payer': 'sender', 'top_up_amount': '0'},
            {'offered_item': self.own_item.pk, 'top_up_payer': 'sender', 'top_up_amount': '1.5'},
            {'offered_item': self.own_item.pk, 'top_up_payer': 'sender', 'top_up_amount': '1000000000000'},
        ]:
            with self.subTest(data=data):
                serializer = CounterOfferInputSerializer(data=data, context={'proposal': self.proposal})
                self.assertFalse(serializer.is_valid())

    def test_review_serializer_accepts_optional_comments_and_rejects_invalid_ratings(self):
        from swap.api.serializers import SwapReviewInputSerializer
        for data in [{'rating': '5'}, {'rating': 4, 'komentar': ''}, {'rating': '3', 'komentar': None}]:
            with self.subTest(data=data):
                serializer = SwapReviewInputSerializer(data=data)
                self.assertTrue(serializer.is_valid(), serializer.errors)
        for data in [{}, {'rating': 0}, {'rating': 6}, {'rating': '4.5'}, {'rating': True}]:
            with self.subTest(data=data):
                self.assertFalse(SwapReviewInputSerializer(data=data).is_valid())

    def test_invalid_counter_payload_keeps_error_contract_and_does_not_mutate(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse('swap:api_swap_counter_offer', args=[self.proposal.pk]),
            data='{"offered_item":"invalid"}', content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('detail', response.json())
        self.assertIn('offered_item', response.json()['errors'])
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, SwapRequest.Status.PENDING)
        self.assertIsNone(self.proposal.offered_item_id)

    def test_reviews_without_comments_bind_identities_on_server(self):
        self.client.force_login(self.viewer)
        for comment in ['omitted', '', None]:
            with self.subTest(comment=comment):
                proposal = SwapRequest.objects.create(
                    sender=self.viewer, recipient=self.owner,
                    requested_item=self.items[Clothing.Status.BARTER],
                    offered_item=self.own_item, status=SwapRequest.Status.COMPLETED,
                )
                import json
                data = {'rating': '5', 'pemberi_review': self.owner.pk, 'penerima_review': self.viewer.pk}
                if comment != 'omitted':
                    data['komentar'] = comment
                response = self.client.post(reverse('swap:api_swap_review', args=[proposal.pk]),
                    data=json.dumps(data), content_type='application/json')
                self.assertEqual(response.status_code, 200)
                review = Review.objects.get(swap_request=proposal)
                self.assertEqual(review.pemberi_review_id, self.viewer.pk)
                self.assertEqual(review.penerima_review_id, self.owner.pk)
                self.assertFalse(review.komentar)


class SwapCancellationRegressionTests(SwapTestBase):
    def test_requester_can_withdraw_without_releasing_items_or_losing_confirmation(self):
        from django.utils import timezone
        from swap.availability import reserved_item_ids
        for status in [SwapRequest.Status.ACCEPTED, SwapRequest.Status.IN_PROGRESS]:
            with self.subTest(status=status):
                proposal = SwapRequest.objects.create(
                    sender=self.viewer, recipient=self.owner, offered_item=self.own_item,
                    requested_item=self.items[Clothing.Status.BARTER], status=status,
                    cancellation_requested_by=self.viewer, cancellation_requested_at=timezone.now(),
                    sender_confirmed_at=timezone.now() if status == SwapRequest.Status.IN_PROGRESS else None,
                )
                original_confirmation = proposal.sender_confirmed_at
                self.client.force_login(self.viewer)
                response = self.client.post(reverse('swap:api_swap_action', args=[proposal.pk, 'keep']),
                    data='{}', content_type='application/json')
                self.assertEqual(response.status_code, 200)
                proposal.refresh_from_db()
                self.assertEqual(proposal.status, status)
                self.assertIsNone(proposal.cancellation_requested_by_id)
                self.assertIsNone(proposal.cancellation_requested_at)
                self.assertEqual(proposal.sender_confirmed_at, original_confirmation)
                self.assertIn(self.own_item.pk, set(reserved_item_ids()))
                self.client.force_login(self.owner)
                incoming = self.client.get(reverse('swap:api_swap_requests_incoming')).json()[0]
                self.assertIsNone(incoming['cancellation_requested_by'])
                proposal.delete()

    def test_outsider_cannot_withdraw_participants_cancellation(self):
        proposal = SwapRequest.objects.create(
            sender=self.viewer, recipient=self.owner, offered_item=self.own_item,
            requested_item=self.items[Clothing.Status.BARTER], status=SwapRequest.Status.ACCEPTED,
            cancellation_requested_by=self.viewer,
        )
        outsider = get_user_model().objects.create_user(username='withdraw_outsider')
        self.client.force_login(outsider)
        response = self.client.post(reverse('swap:api_swap_action', args=[proposal.pk, 'keep']))
        self.assertEqual(response.status_code, 404)
        proposal.refresh_from_db()
        self.assertEqual(proposal.cancellation_requested_by_id, self.viewer.pk)


class SwapWebMobileLifecycleTests(SwapTestBase):
    def test_old_web_error_does_not_turn_successful_api_action_into_conflict(self):
        proposal = SwapRequest.objects.create(
            sender=self.viewer, recipient=self.owner, offered_item=self.own_item,
            requested_item=self.items[Clothing.Status.BARTER],
            status=SwapRequest.Status.ACCEPTED, cancellation_requested_by=self.viewer,
        )
        self.client.force_login(self.owner)
        # Do not follow the redirect: the browser still has an unread error message.
        response = self.client.post(reverse('swap:update_request_status', args=[proposal.pk, 'start']))
        self.assertEqual(response.status_code, 302)
        response = self.client.post(reverse('swap:api_swap_action', args=[proposal.pk, 'keep']),
            data='{}', content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()['request']['cancellation_requested_by'])
        self.assertNotIn('Resolve the cancellation', response.json()['notice'])

    def test_old_web_error_does_not_turn_successful_api_review_into_conflict(self):
        unfinished = SwapRequest.objects.create(
            sender=self.viewer, recipient=self.owner, offered_item=self.own_item,
            requested_item=self.items[Clothing.Status.BARTER],
            status=SwapRequest.Status.ACCEPTED, cancellation_requested_by=self.viewer,
        )
        completed = SwapRequest.objects.create(
            sender=self.viewer, recipient=self.owner,
            status=SwapRequest.Status.COMPLETED,
        )
        self.client.force_login(self.owner)
        self.client.post(reverse('swap:update_request_status', args=[unfinished.pk, 'start']))
        response = self.client.post(reverse('swap:api_swap_review', args=[completed.pk]), {'rating': '5'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['request']['has_reviewed'])
        self.assertEqual(Review.objects.filter(swap_request=completed, pemberi_review=self.owner).count(), 1)
        self.assertNotIn('Resolve the cancellation', response.json()['notice'])

    def test_two_participants_mix_web_and_api_through_completion_and_reviews(self):
        self.client.force_login(self.viewer)
        response = self.client.post(reverse('swap:api_swap_request_create'),
            {'requested_item': self.items[Clothing.Status.TOP_UP].pk})
        self.assertEqual(response.status_code, 201)
        pk = response.json()['request']['id']
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(reverse('swap:counter_offer', args=[pk]), {
            'offered_item': self.own_item.pk, 'top_up_payer': 'sender', 'top_up_amount': '50000',
        }).status_code, 302)
        self.client.force_login(self.viewer)
        countered = self.client.get(reverse('swap:api_swap_requests_outgoing')).json()[0]
        self.assertEqual(countered['status'], 'countered')
        self.assertEqual(countered['top_up_amount'], '50000')
        def action(name):
            return self.client.post(reverse('swap:api_swap_action', args=[pk, name]),
                data='{}', content_type='application/json')
        self.assertEqual(action('accept').status_code, 200)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(reverse('swap:update_request_status', args=[pk, 'start'])).status_code, 302)
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.post(reverse('swap:update_request_status', args=[pk, 'cancel'])).status_code, 302)
        self.assertIsNone(action('keep').json()['request']['cancellation_requested_by'])
        self.client.force_login(self.owner)
        self.assertEqual(action('complete').json()['request']['status'], 'in_progress')
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.post(reverse('swap:update_request_status', args=[pk, 'complete'])).status_code, 302)
        self.assertEqual(self.client.post(reverse('swap:api_swap_review', args=[pk]), {'rating': '5'}).status_code, 200)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(reverse('swap:review', args=[pk]), {'rating': '4'}).status_code, 302)
        self.assertEqual(Review.objects.filter(swap_request_id=pk).count(), 2)
        self.own_item.refresh_from_db()
        self.assertEqual(self.own_item.status, Clothing.Status.SWAPPED)
        final = self.client.get(reverse('swap:api_swap_requests_incoming')).json()[0]
        self.assertEqual(final['status'], 'completed')
        self.assertTrue(final['has_reviewed'])


class SwapBrowserOriginTests(SwapTestBase):
    def setUp(self):
        from rest_framework.test import APIClient
        self.api_client = APIClient(enforce_csrf_checks=True)
        self.api_client.force_login(self.viewer)

    def create(self, origin=None):
        headers = {} if origin is None else {'HTTP_ORIGIN': origin}
        return self.api_client.post(reverse('swap:api_swap_request_create'),
            {'requested_item': self.items[Clothing.Status.BARTER].pk}, format='json', **headers)

    def test_untrusted_browser_cannot_create_using_session_without_csrf(self):
        response = self.create('https://untrusted.example')
        self.assertEqual(response.status_code, 403)
        self.assertFalse(SwapRequest.objects.exists())
        self.assertFalse(Interest.objects.exists())

    def test_untrusted_origin_cannot_read_private_lists(self):
        for name in ['api_swap_items', 'api_swap_interests', 'api_swap_requests_incoming', 'api_swap_requests_outgoing']:
            with self.subTest(endpoint=name):
                response = self.api_client.get(reverse('swap:' + name), HTTP_ORIGIN='https://untrusted.example')
                self.assertEqual(response.status_code, 403)

    def test_originless_native_client_and_same_origin_browser_still_work(self):
        self.assertEqual(self.create().status_code, 201)
        self.assertEqual(self.create('http://testserver').status_code, 200)

    def test_local_browser_is_allowed_only_in_development(self):
        with self.settings(DEBUG=True, PRODUCTION=False):
            self.assertEqual(self.create('http://localhost:3000').status_code, 201)
        with self.settings(DEBUG=False, PRODUCTION=True):
            self.assertEqual(self.create('http://localhost:3000').status_code, 403)

    def test_explicitly_trusted_production_browser_is_allowed(self):
        with self.settings(DEBUG=False, PRODUCTION=True,
                CSRF_TRUSTED_ORIGINS=['https://app.example'], CORS_ALLOWED_ORIGINS=[]):
            self.assertEqual(self.create('https://app.example').status_code, 201)
            self.assertEqual(self.create('https://app.example.attacker.test').status_code, 403)

    def test_null_malformed_and_wrong_port_origins_are_rejected(self):
        for origin in ['null', '', 'https://', 'https://app.example:bad', 'https://user@app.example']:
            with self.subTest(origin=origin):
                self.assertEqual(self.create(origin).status_code, 403)
        with self.settings(DEBUG=False, PRODUCTION=True, CSRF_TRUSTED_ORIGINS=['https://app.example']):
            self.assertEqual(self.create('https://app.example:444').status_code, 403)
            self.assertEqual(self.create('https://app.example:0').status_code, 403)

    def test_foreign_origin_cannot_change_a_participants_transaction(self):
        proposal = SwapRequest.objects.create(
            sender=self.viewer, recipient=self.owner,
            requested_item=self.items[Clothing.Status.BARTER],
            offered_item=self.own_item, status=SwapRequest.Status.COUNTERED,
        )
        for name, args, data in [
            ('api_swap_action', [proposal.pk, 'accept'], {}),
            ('api_swap_review', [proposal.pk], {'rating': '5'}),
        ]:
            with self.subTest(endpoint=name):
                response = self.api_client.post(reverse('swap:' + name, args=args), data,
                    format='json', HTTP_ORIGIN='https://untrusted.example')
                self.assertEqual(response.status_code, 403)
        self.api_client.force_login(self.owner)
        response = self.api_client.post(reverse('swap:api_swap_counter_offer', args=[proposal.pk]),
            {'offered_item': self.own_item.pk}, format='json', HTTP_ORIGIN='https://untrusted.example')
        self.assertEqual(response.status_code, 403)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, SwapRequest.Status.COUNTERED)


class SwapBlockedVisibilityTests(SwapTestBase):
    def test_web_discovery_hides_blocked_owners_in_both_directions(self):
        self.client.force_login(self.viewer)
        for blocker, blocked in [(self.viewer, self.owner), (self.owner, self.viewer)]:
            with self.subTest(blocker=blocker.pk):
                link = Block.objects.create(blocker=blocker, blocked=blocked)
                response = self.client.get(reverse('swap:index'))
                self.assertNotContains(response, self.items[Clothing.Status.BARTER].name)
                self.assertNotContains(response, self.items[Clothing.Status.TOP_UP].name)
                link.delete()

    def test_web_interests_hide_blocked_owners_without_deleting_history(self):
        self.client.force_login(self.viewer)
        interest = Interest.objects.create(user=self.viewer, item=self.items[Clothing.Status.BARTER])
        proposal = SwapRequest.objects.create(sender=self.viewer, recipient=self.owner, requested_item=interest.item)
        Block.objects.create(blocker=self.owner, blocked=self.viewer)
        response = self.client.get(reverse('swap:interested'))
        self.assertNotContains(response, interest.item.name)
        self.assertTrue(Interest.objects.filter(pk=interest.pk).exists())
        self.assertTrue(SwapRequest.objects.filter(pk=proposal.pk).exists())
