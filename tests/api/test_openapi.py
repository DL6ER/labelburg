import json
import os
import re

from app import create_app
from app.labeldesigner import dates

SPEC = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'app', 'labeldesigner', 'openapi.json')


def _api_routes(app) -> dict:
    routes = {}
    for rule in app.url_map.iter_rules():
        if rule.rule.startswith('/labeldesigner/api/'):
            # A variable of the path as OpenAPI writes it, <name> as {name}
            path = re.sub(r'<(?:\w+:)?(\w+)>', r'{\1}', rule.rule)
            routes[path] = sorted(m.lower() for m in rule.methods - {'HEAD', 'OPTIONS'})
    return routes


def test_every_api_route_is_documented():
    # A new route or method needs to be added to openapi.json
    spec = json.load(open(SPEC))
    documented = {path: sorted(operations) for path, operations in spec['paths'].items()}
    assert documented == _api_routes(create_app())


def test_references_resolve():
    spec = json.load(open(SPEC))
    schemas = spec['components']['schemas']
    refs = set()

    def collect(node):
        if isinstance(node, dict):
            if '$ref' in node:
                refs.add(node['$ref'])
            for value in node.values():
                collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)
    collect(spec)
    assert refs
    for ref in refs:
        if ref.startswith('#/components/responses/'):
            assert ref.split('/')[-1] in spec['components']['responses'], ref
            continue
        assert ref.startswith('#/components/schemas/') and ref.split('/')[-1] in schemas, ref


def test_blanks_are_described_once():
    # Every place refers to the shared schema, a change cannot miss one
    spec = json.load(open(SPEC))
    found = []

    def collect(node):
        if isinstance(node, dict):
            if node.get('in') == 'query' and node.get('name') in ('blanks', 'fields'):
                found.append(node['schema'])
            for key, value in node.items():
                if key in ('blanks', 'fields') and isinstance(value, dict):
                    found.append(value)
                collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)
    collect(spec['paths'])
    assert len(found) == 17
    assert all(list(schema) == ['$ref'] for schema in found)


def test_settings_not_saved_are_documented():
    # Each of these answers 500 for a file it cannot write or does not trust
    spec = json.load(open(SPEC))
    for path in ('settings', 'settings/labels', 'printers/add', 'printers/remove', 'calibration'):
        answer = spec['paths'][f'/labeldesigner/api/{path}']['post']['responses'].get('500')
        assert answer == {'description': 'Not saved: the file could not be written, or it is not valid and was left as it is.',
                          'content': {'application/json': {'schema': {'$ref': '#/components/schemas/Result'}}}}, path


def test_spec_is_served(tmp_path):
    client = create_app().test_client()
    response = client.get('/labeldesigner/api/openapi.json')
    assert response.status_code == 200
    assert response.get_json()['openapi'] == '3.1.0'


def test_the_answer_of_a_print_request_tells_every_state_of_a_job():
    # A job may print, fail or be removed before its request is answered,
    # only one read later may have printed as the server stopped
    schemas = json.load(open(SPEC))['components']['schemas']
    assert [*schemas['QueuedAnswer']['properties']['state']['enum'], 'unknown'] == schemas['QueueJob']['properties']['state']['enum']


def test_a_job_tells_where_it_comes_from():
    from app.labeldesigner import print_queue
    told = print_queue.Job('id', 'key', 'Label', 1, 'api').told()
    # The routes add the progress and the start of the server
    assert set(json.load(open(SPEC))['components']['schemas']['QueueJob']['properties']) == {*told, 'progress', 'start'}


def test_a_busy_printer_names_both_reasons_of_the_refusal():
    # The line is full, or the waiting jobs hold too many large images
    spec = json.load(open(SPEC))
    for path in ('/labeldesigner/api/print', '/labeldesigner/api/repository/print', '/labeldesigner/api/demos/print',
                 '/labeldesigner/api/webhook/print', '/labeldesigner/api/homebox', '/labeldesigner/api/kept/{name}',
                 '/labeldesigner/api/fridge-assistant/print', '/labeldesigner/api/calibration/print',
                 '/labeldesigner/api/feed'):
        description = spec['paths'][path]['post']['responses']['503']['description']
        assert 'line of the printer is full' in description and 'large images' in description, path


def test_the_languages_of_dates_are_documented():
    spec = json.load(open(SPEC))
    assert spec['components']['schemas']['LabelSettings']['properties']['date_language']['enum'] == ['', *sorted(dates.LANGUAGES)]


def test_every_request_but_the_webhook_may_be_refused_without_the_password():
    # LABELBURG_PASSWORD is optional: no security is one of the choices
    spec = json.load(open(SPEC))
    assert spec['security'] == [{}, {'password': []}, {'passwordBasic': []}]
    schemes = spec['components']['securitySchemes']
    assert (schemes['password']['scheme'], schemes['passwordBasic']['scheme']) == ('bearer', 'basic')
    for path, operations in spec['paths'].items():
        for method, operation in operations.items():
            if path == '/labeldesigner/api/webhook/print':
                assert operation['security'] == [{'webhookPassword': []}]
                continue
            assert 'security' not in operation, (method, path)
            if '/fridge-assistant/' in path:
                # Answered as Fridge Assistant reads it
                for status in ('401', '429'):
                    assert operation['responses'][status]['content']['application/json']['schema'] == {
                        '$ref': '#/components/schemas/FridgeAssistantAnswer'}, (method, path)
                continue
            assert operation['responses']['401'] == {'$ref': '#/components/responses/PasswordRequired'}, (method, path)
            assert operation['responses']['429'] == {'$ref': '#/components/responses/TooManyTries'}, (method, path)



def test_rules_boxes_and_tables_are_documented():
    spec = json.load(open(SPEC))
    schemas = spec['components']['schemas']
    assert {'rule', 'box'} <= set(schemas['TextLine']['properties'])
    assert schemas['Label']['properties']['table']['enum'] == [0, 1]
