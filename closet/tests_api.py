import shutil
import tempfile
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from .models import Clothing

User = get_user_model()
TEST_MEDIA_ROOT = tempfile.mkdtemp(prefix='tcc-api-media-')
TEST_STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


def make_photo(name='photo.png'):
    buf = BytesIO()
    Image.new('RGB', (10, 10), 'white').save(buf, format='PNG')
    return SimpleUploadedFile(name, buf.getvalue(), content_type='image/png')


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT, STORAGES=TEST_STORAGES)
class ClosetListAPITests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEST_MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        self.alice = User.objects.create_user('alice', password='pass12345')
        self.bob = User.objects.create_user('bob', password='pass12345')
        self.url = reverse('closet:api_items')

    def make_item(self, owner, name, **kw):
        return Clothing.objects.create(owner=owner, name=name, photo=make_photo(), **kw)

    def test_requires_login(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 403)
        # Flutter memeriksa kata "credentials" pada pesan ini (lihat ChatService)
        self.assertIn('credentials', resp.json()['detail'].lower())

    def test_returns_only_my_items_newest_first(self):
        self.make_item(self.alice, 'First')
        self.make_item(self.alice, 'Second')
        self.make_item(self.bob, 'Bobs')
        self.client.login(username='alice', password='pass12345')
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual([i['name'] for i in resp.json()], ['Second', 'First'])

    def test_item_fields_and_absolute_photo_url(self):
        self.make_item(self.alice, 'Jacket', size='L', condition='very_good', status='barter')
        self.client.login(username='alice', password='pass12345')
        item = self.client.get(self.url).json()[0]
        for key in ['id', 'name', 'photo', 'size', 'size_display', 'condition',
                    'condition_display', 'description', 'status', 'status_display',
                    'owner', 'created_at']:
            self.assertIn(key, item)
        self.assertEqual(item['owner'], 'alice')
        self.assertEqual(item['status_display'], 'Open to swap')
        self.assertTrue(item['photo'].startswith('http'))

    def test_empty_list(self):
        self.client.login(username='alice', password='pass12345')
        self.assertEqual(self.client.get(self.url).json(), [])

    def test_filters(self):
        self.make_item(self.alice, 'Red Dress', size='S', status='barter')
        self.make_item(self.alice, 'Blue Jeans', size='L')
        self.client.login(username='alice', password='pass12345')
        self.assertEqual(len(self.client.get(self.url, {'q': 'dress'}).json()), 1)
        self.assertEqual(len(self.client.get(self.url, {'size': 'L'}).json()), 1)
        self.assertEqual(len(self.client.get(self.url, {'status': 'barter'}).json()), 1)


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT, STORAGES=TEST_STORAGES)
class ClosetWriteAPITests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user('alice', password='pass12345')
        self.bob = User.objects.create_user('bob', password='pass12345')
        self.list_url = reverse('closet:api_items')
        self.client.login(username='alice', password='pass12345')

    def detail(self, pk):
        return reverse('closet:api_item_detail', args=[pk])

    def patch_json(self, pk, body):
        return self.client.patch(self.detail(pk), data=body, content_type='application/json')

    def test_detail_owner_and_other_user(self):
        mine = Clothing.objects.create(owner=self.alice, name='Mine', photo=make_photo())
        theirs = Clothing.objects.create(owner=self.bob, name='Theirs', photo=make_photo())
        self.assertEqual(self.client.get(self.detail(mine.pk)).json()['name'], 'Mine')
        self.assertEqual(self.client.get(self.detail(theirs.pk)).status_code, 404)

    def test_create_requires_photo(self):
        resp = self.client.post(self.list_url, {'name': 'No photo'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('photo', resp.json())

    def test_create_item(self):
        resp = self.client.post(self.list_url, {
            'name': 'Coat', 'size': 'M', 'condition': 'good',
            'status': 'barter', 'photo': make_photo(),
        })
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.json()['owner'], 'alice')
        self.assertEqual(Clothing.objects.get(name='Coat').owner, self.alice)

    def test_cannot_create_as_swapped(self):
        resp = self.client.post(self.list_url, {
            'name': 'X', 'status': 'swapped', 'photo': make_photo(),
        })
        self.assertEqual(resp.status_code, 400)

    def test_patch_updates_fields(self):
        item = Clothing.objects.create(owner=self.alice, name='Old', photo=make_photo())
        resp = self.patch_json(item.pk, '{"name": "New", "status": "donate"}')
        self.assertEqual(resp.status_code, 200)
        item.refresh_from_db()
        self.assertEqual((item.name, item.status), ('New', 'donate'))

    def test_patch_other_users_item_is_404(self):
        item = Clothing.objects.create(owner=self.bob, name='Bobs', photo=make_photo())
        self.assertEqual(self.patch_json(item.pk, '{"name": "Hacked"}').status_code, 404)

    def test_delete_item(self):
        item = Clothing.objects.create(owner=self.alice, name='Bye', photo=make_photo())
        self.assertEqual(self.client.delete(self.detail(item.pk)).status_code, 204)
        self.assertFalse(Clothing.objects.filter(pk=item.pk).exists())

    def test_delete_swapped_item_is_blocked(self):
        item = Clothing.objects.create(
            owner=self.alice, name='Gone', photo=make_photo(), status='swapped',
        )
        self.assertEqual(self.client.delete(self.detail(item.pk)).status_code, 409)
        self.assertTrue(Clothing.objects.filter(pk=item.pk).exists())

    def test_cannot_change_status_of_swapped_item(self):
        item = Clothing.objects.create(
            owner=self.alice, name='Gone', photo=make_photo(), status='swapped',
        )
        self.assertEqual(self.patch_json(item.pk, '{"status": "personal"}').status_code, 400)


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT, STORAGES=TEST_STORAGES)
class UserClosetAPITests(TestCase):
    def setUp(self):
        self.bob = User.objects.create_user('bob', password='pass12345')
        Clothing.objects.create(owner=self.bob, name='Offered', photo=make_photo(), status='barter')
        Clothing.objects.create(owner=self.bob, name='Private', photo=make_photo())
        self.url = reverse('closet:api_user_items', args=['bob'])

    def test_public_shows_only_offered(self):
        resp = self.client.get(self.url)  # guest, tanpa login
        self.assertEqual(resp.status_code, 200)
        self.assertEqual([i['name'] for i in resp.json()], ['Offered'])

    def test_unknown_user_404(self):
        resp = self.client.get(reverse('closet:api_user_items', args=['nobody']))
        self.assertEqual(resp.status_code, 404)
