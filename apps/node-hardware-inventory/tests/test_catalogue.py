"""Catalogue graph, preservation, single-attempt recovery and placement identity boundaries."""
import copy
import threading
import unittest
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from catalogue import Catalogue, validate_catalogue
from placement import reconcile_placement, validate_placement
from runtime import APIError, InventoryError
from test_placement import Client, NODE, DEVICE


def settings():
    return {'enabled': True, 'dry_run': False, 'fields': {}, 'catalogue': {'enabled': True, 'resources': {
        'region': {'create': True, 'objects': {'west': {'name': 'West', 'slug': 'west'}}},
        'site': {'create': True, 'objects': {'a': {'name': 'A', 'slug': 'a', 'region': {'catalogue': 'west'}}}},
        'location': {'create': True, 'objects': {'room': {'name': 'Room', 'slug': 'room', 'site': {'catalogue': 'a'}}}},
        'rack': {'create': True, 'objects': {'rack': {'name': 'Rack', 'site': {'catalogue': 'a'}, 'location': {'catalogue': 'room'}}}}
    }}}


MAPPING = {'device_id': 42, 'placement': {'region': {'catalogue': 'west'}, 'site': {'catalogue': 'a'},
                                         'location': {'catalogue': 'room'}, 'rack': {'catalogue': 'rack'}}}


class Store(Client):
    def __init__(self):
        super().__init__()
        self.objects = {}
        self.next_id = 100
        self.fault = None
        self.post_hook = None
        self.lock = threading.RLock()

    def listing(self, path, filters=None):
        with self.lock:
            self.calls.append(('GET', path))
            return [copy.deepcopy(v) for k, v in self.objects.items() if k.rsplit('/', 2)[0] + '/' == path]

    def request(self, method, path, payload=None, headers=None):
        if method != 'POST':
            return super().request(method, path, payload, headers)
        if self.post_hook:
            self.post_hook()
        with self.lock:
            self.calls.append(('POST', path, copy.deepcopy(payload)))
            if self.fault == 'deny':
                raise APIError(403)
            # Fake native uniqueness; real serializer/database is covered separately.
            rows = self.listing(path)
            if any(r.get('name') == payload['name'] or payload.get('slug') and r.get('slug') == payload['slug'] for r in rows):
                raise APIError(400)
            self.next_id += 1
            obj = {**copy.deepcopy(payload), 'id': self.next_id}
            self.objects[path + str(self.next_id) + '/'] = obj
            if self.fault == 'lost':
                raise APIError(0)
            return copy.deepcopy(obj), {}


class CatalogueTests(unittest.TestCase):
    def run_reconcile(self, store=None, value=None, mapping=None, global_dry=False):
        store = store or Store()
        value = value or settings()
        config = {'placement': validate_placement(value, {'n': mapping or MAPPING}), 'dry_run': global_dry, 'cluster_id': 'test'}
        return reconcile_placement(NODE, mapping or MAPPING, config, 'node-a', store, store.device)

    def test_create_hierarchy_replay_and_no_catalogue_repair(self):
        store = Store()
        result = self.run_reconcile(store)
        self.assertEqual(result['status'], 'applied')
        self.assertEqual(len(result['catalogue']['created']), 4)
        self.assertEqual(self.run_reconcile(store)['status'], 'unchanged')
        self.assertEqual(len([c for c in store.calls if c[0] == 'POST']), 4)
        self.assertTrue(all(c[1] == 'api/dcim/devices/42/' for c in store.calls if c[0] == 'PATCH'))

    def test_dryruns_and_disabled_never_create(self):
        for global_dry, placement_dry in [(True, False), (False, True)]:
            store, value = Store(), settings()
            value['dry_run'] = placement_dry
            result = self.run_reconcile(store, value, global_dry=global_dry)
            self.assertEqual(len(result['catalogue']['proposed']), 4)
            self.assertTrue(all(c[0] == 'GET' for c in store.calls))
        value, store = settings(), Store()
        value['catalogue']['enabled'] = False
        result = self.run_reconcile(store, value)
        self.assertEqual(result['status'], 'blocked')
        self.assertIn({'field': 'catalogue', 'reason': 'catalogue_disabled'}, result['issues'])
        self.assertTrue(all(c[0] == 'GET' for c in store.calls))

    def test_all_missing_switches_and_retained_conflicts_preflight(self):
        value, store = settings(), Store()
        value['catalogue']['resources']['rack']['create'] = False
        with self.assertRaises(InventoryError): self.run_reconcile(store, value)
        self.assertFalse(any(c[0] == 'POST' for c in store.calls))
        store = Store()
        store.device['parent_device'] = {'id': 9}
        self.assertEqual(self.run_reconcile(store)['status'], 'blocked')
        self.assertFalse(any(c[0] == 'POST' for c in store.calls))

    def test_curated_foreign_and_drift_collisions(self):
        for marker in ('curated', 'node-inventory:placement:v1:foreign'):
            store = Store()
            store.objects['api/dcim/regions/1/'] = {'id': 1, 'parent': None, 'name': 'West', 'slug': 'west', 'description': marker}
            with self.assertRaises(InventoryError): self.run_reconcile(store)
            self.assertFalse(any(c[0] == 'POST' for c in store.calls))
        store = Store(); self.run_reconcile(store)
        for obj in store.objects.values():
            if obj.get('slug') == 'west': obj['slug'] = 'operator-changed'
        with self.assertRaises(InventoryError): self.run_reconcile(store)
        self.assertEqual(len([c for c in store.calls if c[0] == 'POST']), 4)

    def test_lost_response_recovered_without_retry(self):
        store = Store(); store.fault = 'lost'
        self.assertEqual(self.run_reconcile(store)['status'], 'applied')
        self.assertEqual(len([c for c in store.calls if c[0] == 'POST']), 4)

    def test_partial_creates_replay(self):
        store = Store()
        original = store.request
        def request(method, path, *args, **kwargs):
            if method == 'POST' and path == 'api/dcim/locations/': raise APIError(403)
            return original(method, path, *args, **kwargs)
        store.request = request
        result = self.run_reconcile(store)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(len(result['catalogue']['created']), 2)
        self.assertEqual(len(store.objects), 2)
        self.assertFalse(any(c[0] == 'PATCH' for c in store.calls))
        store.request = original
        self.assertEqual(self.run_reconcile(store)['status'], 'applied')
        self.assertEqual(len(store.objects), 4)

    def test_uid_change_after_creation_blocks_device_patch(self):
        store = Store()
        original = store.request
        def request(method, path, *args, **kwargs):
            result = original(method, path, *args, **kwargs)
            if method == 'POST': store.device['custom_fields']['kubernetes_lifecycle']['node_uid'] = 'replacement'
            return result
        store.request = request
        with self.assertRaises(InventoryError): self.run_reconcile(store)
        self.assertFalse(any(c[0] == 'PATCH' for c in store.calls))

    def test_event_coordinated_race_accepts_exact_owned_winner(self):
        store, barrier = Store(), threading.Barrier(2)
        store.post_hook = lambda: barrier.wait(timeout=5)
        errors, ids = [], []
        def create():
            try:
                cat = Catalogue(settings()['catalogue'], 'test', store)
                cat.resolve('region', {'catalogue': 'west'})
                ids.append(cat.create())
            except Exception as error: errors.append(error)
        threads = [threading.Thread(target=create) for _ in range(2)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(10)
        self.assertEqual(errors, [])
        self.assertEqual(len(ids), 2)
        self.assertEqual(len(store.objects), 1)
        self.assertEqual(len([c for c in store.calls if c[0] == 'POST']), 2)

    def test_nullable_fields_must_be_observed_and_sentinel_text_is_literal(self):
        store = Store()
        self.run_reconcile(store)
        region = next(obj for obj in store.objects.values() if obj.get('slug') == 'west')
        del region['parent']
        before = len(store.calls)
        with self.assertRaises(InventoryError): self.run_reconcile(store)
        self.assertTrue(all(c[0] == 'GET' for c in store.calls[before:]))
        value, store = settings(), Store()
        descriptor = value['catalogue']['resources']['site']['objects']['a']
        descriptor['name'] = descriptor['facility'] = '@catalogue:region:west'
        self.run_reconcile(store, value)
        site = next(obj for obj in store.objects.values() if obj.get('slug') == 'a')
        self.assertEqual(site['name'], '@catalogue:region:west')
        self.assertEqual(site['facility'], '@catalogue:region:west')

    def test_symbolic_cross_site_parents_racks_and_cluster_scopes_block_before_post(self):
        for case in ('parent', 'rack', 'cluster'):
            with self.subTest(case=case):
                value, store = settings(), Store()
                resources = value['catalogue']['resources']
                resources['site']['objects']['b'] = {'name': 'B', 'slug': 'b'}
                resources['location']['objects']['foreign'] = {'name': 'Foreign', 'slug': 'foreign', 'site': {'catalogue': 'b'}}
                mapping = copy.deepcopy(MAPPING)
                if case == 'parent': resources['location']['objects']['room']['parent'] = {'catalogue': 'foreign'}
                if case == 'rack': resources['rack']['objects']['rack']['location'] = {'catalogue': 'foreign'}
                if case == 'cluster':
                    store.objects['api/virtualization/cluster-types/1/'] = {'id': 1}
                    store.objects['api/virtualization/cluster-groups/2/'] = {'id': 2}
                    resources['cluster'] = {'create': True, 'objects': {'compute': {'name': 'Compute', 'type': 1, 'group': 2, 'scope': {'type': 'dcim.site', 'reference': {'catalogue': 'b'}}}}}
                    mapping['placement']['cluster'] = {'catalogue': 'compute'}
                self.assertEqual(self.run_reconcile(store, value, mapping)['status'], 'blocked')
                self.assertTrue(all(c[0] == 'GET' for c in store.calls))

    def test_incomplete_or_forbidden_reads_and_wrong_ids_do_not_write(self):
        for case in ('forbidden', 'partial', 'wrong_id'):
            store = Store()
            if case == 'forbidden':
                store.listing = lambda *args: (_ for _ in ()).throw(APIError(403))
            elif case == 'partial':
                store.listing = lambda *args: (_ for _ in ()).throw(InventoryError('incomplete API list'))
            else:
                value = settings()
                value['catalogue']['resources']['site']['objects']['a']['region'] = 1
                store.objects['api/dcim/regions/1/'] = {'id': 2}
            with self.assertRaises(InventoryError): self.run_reconcile(store, value if case == 'wrong_id' else None)
            self.assertTrue(all(c[0] == 'GET' for c in store.calls))

    def test_race_winner_foreign_or_incompatible_is_not_adopted(self):
        for case in ('foreign', 'incompatible'):
            store = Store()
            cat = Catalogue(settings()['catalogue'], 'test', store)
            cat.resolve('region', {'catalogue': 'west'})
            def winner():
                payload = dict(cat.entries['region', 'west']['payload'], id=1)
                if case == 'foreign': payload['description'] = 'curated'
                else: payload['name'] = 'Different'
                store.objects['api/dcim/regions/1/'] = payload
                store.post_hook = None
            store.post_hook = winner
            with self.assertRaises(InventoryError): cat.create()
            self.assertEqual(len(store.objects), 1)
            self.assertEqual(len([c for c in store.calls if c[0] == 'POST']), 1)

    def test_412_replan_reuses_catalogue_and_null_missing_etag_blocks_creates(self):
        store = Store()
        store.race = lambda client: None
        self.assertEqual(self.run_reconcile(store)['status'], 'applied')
        self.assertEqual(len([c for c in store.calls if c[0] == 'POST']), 4)
        store = Store()
        original = store.request
        store.request = lambda *args, **kwargs: (original(*args, **kwargs)[0], {})
        with self.assertRaises(InventoryError): self.run_reconcile(store)
        self.assertTrue(all(c[0] == 'GET' for c in store.calls))

    def test_choice_fields_and_duplicate_configured_name(self):
        payload = {'width': 19, 'status': 'active', 'parent': None}
        self.assertTrue(Catalogue.compatible({'width': {'value': 19, 'label': '19 inches'}, 'status': {'value': 'active'}, 'parent': None}, payload))
        self.assertFalse(Catalogue.compatible({'width': {'value': True}, 'status': {'value': 'active'}, 'parent': None}, payload))
        value = settings()['catalogue']
        value['resources']['site']['objects']['duplicate'] = {'name': 'A', 'slug': 'different'}
        with self.assertRaises(InventoryError): validate_catalogue(value)

    def test_repeated_etag_conflicts_do_not_repeat_catalogue_posts(self):
        store = Store()
        original = store.request
        def conflict(method, *args, **kwargs):
            if method == 'PATCH': raise APIError(412)
            return original(method, *args, **kwargs)
        store.request = conflict
        with self.assertRaises(APIError): self.run_reconcile(store)
        self.assertEqual(len([c for c in store.calls if c[0] == 'POST']), 4)

    def test_duplicate_json_keys_are_rejected(self):
        import tempfile
        from runtime import load_config
        with tempfile.NamedTemporaryFile(mode='w+') as stream:
            stream.write('{"cluster_id":"test","placement":{"catalogue":{"enabled":true,"enabled":false}}}')
            stream.flush()
            with self.assertRaises(InventoryError): load_config(stream.name)

    def test_malformed_statuses_and_unknown_attributes_are_inventory_errors(self):
        for bad in ([], {}, True, 'invented'):
            value = settings()['catalogue']
            value['resources']['site']['objects']['a']['status'] = bad
            with self.assertRaises(InventoryError): validate_catalogue(value)
        for field, bad in [('description', 'spoof'), ('custom_fields', {}), ('site', True)]:
            value = settings()['catalogue']
            value['resources']['location']['objects']['room'][field] = bad
            with self.assertRaises(InventoryError): validate_catalogue(value)

    def test_schema_cycles_missing_refs_and_agent_mapping_compatibility(self):
        value = settings()
        value['catalogue']['resources']['region']['objects']['west']['parent'] = {'catalogue': 'west'}
        with self.assertRaises(InventoryError): validate_catalogue(value['catalogue'])
        value['catalogue']['resources']['region']['objects']['west']['parent'] = {'catalogue': 'missing'}
        with self.assertRaises(InventoryError): validate_catalogue(value['catalogue'])
        validate_placement({}, {'n': MAPPING})
        for kind, field in [('rack', 'location'), ('cluster', 'group')]:
            value = settings()
            value['catalogue']['resources'][kind] = {'objects': {'bad': {'name': 'Bad', 'site': 1}}}
            with self.assertRaises(InventoryError): validate_catalogue(value['catalogue'])


if __name__ == '__main__': unittest.main()
