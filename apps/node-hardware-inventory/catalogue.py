"""Static, opt-in placement catalogue: observe first, create once, never adopt or repair."""
import hashlib
import json
import re
from runtime import APIError, InventoryError

ENDPOINTS = {'region': 'dcim/regions', 'site': 'dcim/sites', 'location': 'dcim/locations',
             'rack': 'dcim/racks', 'cluster': 'virtualization/clusters',
             'type': 'virtualization/cluster-types', 'group': 'virtualization/cluster-groups'}
RELATIONS = {'region': {'parent': 'region'}, 'site': {'region': 'region'},
             'location': {'site': 'site', 'parent': 'location'},
             'rack': {'site': 'site', 'location': 'location'},
             'cluster': {'type': 'type', 'group': 'group'}}
FIELDS = {'region': {'name', 'slug', 'parent'}, 'site': {'name', 'slug', 'region', 'status', 'facility'},
          'location': {'name', 'slug', 'site', 'parent', 'status', 'facility'},
          'rack': {'name', 'site', 'location', 'status', 'u_height', 'width'},
          'cluster': {'name', 'type', 'group', 'status', 'scope'}}
STATUSES = {'site': {'planned', 'staging', 'active', 'decommissioning', 'retired'},
            'location': {'planned', 'staging', 'active', 'decommissioning', 'retired'},
            'rack': {'reserved', 'available', 'planned', 'active', 'deprecated'},
            'cluster': {'planned', 'staging', 'active', 'decommissioning', 'offline'}}


def is_reference(value):
    return (type(value) is int and value > 0 or isinstance(value, dict) and
            set(value) == {'catalogue'} and isinstance(value['catalogue'], str) and
            bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}', value['catalogue'])))


def token(kind, key):
    return '@catalogue:' + kind + ':' + key


def rid(value):
    return value.get('id') if isinstance(value, dict) else value


def validate_catalogue(value):
    if not isinstance(value, dict) or set(value) - {'enabled', 'resources'}:
        raise InventoryError('invalid placement catalogue')
    result = {'enabled': False, 'resources': {}, **value}
    if type(result['enabled']) is not bool or not isinstance(result['resources'], dict) or set(result['resources']) - set(FIELDS):
        raise InventoryError('invalid catalogue resources')
    graph, identities = {}, set()
    for kind, resource in result['resources'].items():
        if (not isinstance(resource, dict) or set(resource) - {'create', 'objects'} or
                type(resource.get('create', False)) is not bool or not isinstance(resource.get('objects', {}), dict)):
            raise InventoryError('invalid catalogue resource')
        for key, descriptor in resource.get('objects', {}).items():
            if not is_reference({'catalogue': key}) or not isinstance(descriptor, dict) or set(descriptor) - FIELDS[kind]:
                raise InventoryError('invalid catalogue descriptor')
            required = {'name'} | ({'slug'} if kind in ('region', 'site', 'location') else set())
            required |= {'site'} if kind in ('location', 'rack') else set()
            required |= {'location'} if kind == 'rack' else set()
            required |= {'group', 'type'} if kind == 'cluster' else set()
            if not required <= set(descriptor):
                raise InventoryError('missing catalogue descriptor field')
            for field in ('name', 'slug', 'facility'):
                if field in descriptor and (not isinstance(descriptor[field], str) or
                        not descriptor[field].strip() or descriptor[field] != descriptor[field].strip() or len(descriptor[field]) > (50 if field == 'facility' else 100)):
                    raise InventoryError('invalid catalogue text')
            if 'slug' in descriptor and not re.fullmatch(r'[-a-zA-Z0-9_]+', descriptor['slug']):
                raise InventoryError('invalid catalogue slug')
            if 'status' in descriptor and (not isinstance(descriptor['status'], str) or descriptor['status'] not in STATUSES.get(kind, set())):
                raise InventoryError('invalid catalogue status')
            for field, bounds in [('u_height', (1, 100)), ('width', (10, 23))]:
                if field in descriptor and (type(descriptor[field]) is not int or not bounds[0] <= descriptor[field] <= bounds[1] or field == 'width' and descriptor[field] not in (10, 19, 21, 23)):
                    raise InventoryError('invalid catalogue rack dimension')
            dependencies = []
            for field, target in RELATIONS[kind].items():
                if field not in descriptor:
                    continue
                ref = descriptor[field]
                if not is_reference(ref) or target in ('type', 'group') and type(ref) is not int:
                    raise InventoryError('invalid catalogue relationship')
                if isinstance(ref, dict):
                    dependencies.append((target, ref['catalogue']))
            if 'scope' in descriptor:
                scope = descriptor['scope']
                if (not isinstance(scope, dict) or set(scope) != {'type', 'reference'} or
                        scope['type'] not in ('dcim.site', 'dcim.location') or not is_reference(scope['reference'])):
                    raise InventoryError('invalid catalogue cluster scope')
                if isinstance(scope['reference'], dict):
                    dependencies.append((scope['type'].split('.')[1], scope['reference']['catalogue']))
            graph[kind, key] = dependencies
            # Catch duplicate configured identities even before selecting a Node.
            fields = {'region': ('parent', 'slug'), 'site': ('slug',), 'location': ('site', 'parent', 'slug'),
                      'rack': ('location', 'name'), 'cluster': ('group', 'name')}[kind]
            variants = [fields]
            if 'slug' in fields:
                variants.append(tuple('name' if f == 'slug' else f for f in fields))
            for unique_fields in variants:
                identity = (kind, unique_fields, json.dumps([descriptor.get(f) for f in unique_fields], sort_keys=True))
                if identity in identities:
                    raise InventoryError('duplicate catalogue identity')
                identities.add(identity)
    visited, active = set(), set()
    def visit(item):
        if item in active or item not in graph:
            raise InventoryError('cyclic or missing catalogue dependency')
        if item in visited:
            return
        active.add(item)
        for dep in graph[item]:
            visit(dep)
        active.remove(item)
        visited.add(item)
    for item in graph:
        visit(item)
    return result


class Catalogue:
    def __init__(self, settings, cluster_id, client):
        self.settings, self.client, self.cluster_id = settings, client, cluster_id
        self.objects, self.entries, self.order, self.missing, self.created = {}, {}, [], [], []

    def marker(self, kind, key):
        digest = lambda value: hashlib.sha256(value.encode()).hexdigest()
        return 'node-inventory:placement:v1:%s:%s:%s' % (digest(self.cluster_id), kind, digest(key))

    def get(self, kind, identity):
        item = kind, identity
        if item not in self.objects:
            obj = self.client.get('api/%s/%s/' % (ENDPOINTS[kind], identity))
            if not isinstance(obj, dict) or type(obj.get('id')) is not type(identity) or obj.get('id') != identity:
                raise InventoryError('catalogue reference identity mismatch')
            self.objects[item] = obj
        return self.objects[item]

    def resolve(self, kind, ref):
        if type(ref) is int:
            self.get(kind, ref)
            return ref
        if not self.settings.get('enabled'):
            raise InventoryError('placement catalogue is disabled')
        key = ref['catalogue']
        item = kind, key
        if item in self.entries:
            return self.entries[item]['id']
        resource = self.settings['resources'].get(kind, {})
        descriptor = resource.get('objects', {}).get(key)
        if descriptor is None:
            raise InventoryError('unknown catalogue selection')
        payload = {'name': descriptor['name'], 'description': self.marker(kind, key)}
        for field, value in descriptor.items():
            if field in RELATIONS[kind]:
                payload[field] = self.resolve(RELATIONS[kind][field], value)
            elif field == 'scope':
                payload['scope_type'] = value['type']
                payload['scope_id'] = self.resolve(value['type'].split('.')[1], value['reference'])
            else:
                payload[field] = value
        for field in RELATIONS[kind]:
            payload.setdefault(field, None)
        if kind != 'region':
            payload.setdefault('status', 'active')
        if kind in ('site', 'location'):
            payload.setdefault('facility', '')
        if kind == 'rack':
            payload.setdefault('u_height', 42)
            payload.setdefault('width', 19)
        if kind == 'cluster':
            payload.setdefault('scope_type', None)
            payload.setdefault('scope_id', None)
        scopes = {'region': ('parent',), 'site': (), 'location': ('site', 'parent'), 'rack': ('location',), 'cluster': ('group',)}[kind]
        for other in self.entries.values():
            prior = other['payload']
            if other['kind'] == kind and all(payload.get(f) == prior.get(f) for f in scopes) and (payload['name'] == prior['name'] or 'slug' in payload and payload['slug'] == prior.get('slug')):
                raise InventoryError('duplicate selected catalogue identity')
        existing = self.lookup(kind, payload)
        identity = existing['id'] if existing else token(kind, key)
        self.entries[item] = {'id': identity, 'payload': payload, 'kind': kind, 'key': key}
        self.objects[kind, identity] = existing or {**payload, 'id': identity}
        self.order.append(item)
        if not existing:
            if not resource.get('create', False):
                raise InventoryError('catalogue creation disabled for missing resource')
            self.missing.append(item)
        return identity

    def lookup(self, kind, payload):
        # Full collection visibility is required: filtered results cannot prove absence
        # of collisions on a second unique constraint (name versus slug).
        rows = self.client.listing('api/%s/' % ENDPOINTS[kind])
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise InventoryError('incomplete catalogue observation')
        owned = [row for row in rows if row.get('description') == payload['description']]
        if owned and (len(owned) != 1 or not self.compatible(owned[0], payload)):
            raise InventoryError('catalogue ownership descriptor drift')
        matches = []
        scopes = {'region': ('parent',), 'site': (), 'location': ('site', 'parent'),
                  'rack': ('location',), 'cluster': ('group',)}[kind]
        for row in rows:
            if all(rid(row.get(f)) == payload.get(f) for f in scopes) and (
                    row.get('name') == payload['name'] or 'slug' in payload and row.get('slug') == payload['slug']):
                matches.append(row)
        if not matches:
            return None
        if len(matches) != 1 or not self.compatible(matches[0], payload):
            raise InventoryError('catalogue collision or descriptor drift')
        if type(matches[0].get('id')) is not int or matches[0]['id'] <= 0:
            raise InventoryError('invalid catalogue object identity')
        return matches[0]

    @staticmethod
    def compatible(obj, payload):
        for field, value in payload.items():
            if field not in obj:
                return False
            observed = obj.get(field)
            if field in ('status', 'width') and isinstance(observed, dict):
                observed = observed.get('value')
            elif field in ('parent', 'region', 'site', 'location', 'group', 'type'):
                observed = rid(observed)
            if type(observed) is not type(value) or observed != value:
                return False
        return True

    def create(self):
        replacements = {}
        for item in self.order:
            entry = self.entries[item]
            if item not in self.missing:
                continue
            payload = {k: replacements.get(v, v) if k in set(RELATIONS[entry['kind']]) | {'scope_id'} else v
                       for k, v in entry['payload'].items()}
            obj = self.lookup(entry['kind'], payload)
            if obj is None:
                try:
                    self.client.request('POST', 'api/%s/' % ENDPOINTS[entry['kind']], payload)
                except APIError as error:
                    if error.status not in (0, 400, 409, 429, 500, 502, 503, 504):
                        raise
                # Never trust a POST body or retry a potentially successful POST.
                obj = self.lookup(entry['kind'], payload)
                if obj is None:
                    raise InventoryError('catalogue create outcome unresolved')
                self.created.append({'resource': entry['kind'], 'key': entry['key'], 'id': obj['id']})
            replacements[entry['id']] = obj['id']
        return replacements

    def proposals(self):
        return [{'resource': kind, 'key': key} for kind, key in self.missing]
