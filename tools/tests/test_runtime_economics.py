"""Independent fixtures for authority preservation and complete-operation accounting."""
import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, TOOLS / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


routing = load('route_runtime')
accounting = load('usage_accounting')


def request():
    return {"phase": "initial", "sourceRevision": "source-abc", "authorityRevision": "rev-2", "currentRevision": "rev-2",
            "nextCheck": "before native dispatch", "constraints": {"spendPools": ["included"],
            "dataClasses": ["private"], "maxSpend": "10", "spent": "7", "spendUnit": "credits", "ownerRule": "retain"},
            "routes": [{"id": "fallback", "model": "small", "effort": "medium", "provider": "a",
                        "harness": "local", "supported": dict.fromkeys(routing.CONTROLS, True),
                        "authorized": True, "authorityRevision": "rev-2", "available": True,
                        "spendPool": "included", "dataClasses": ["private"], "priority": 2,
                        "estimatedCharge": "2", "spendUnit": "credits"}]}


def event(identity, inputs, outputs, covers=None, kind='root'):
    return {"id": identity, "kind": kind, "covers": covers or [],
            "inputAccounting": "inclusive", "outputAccounting": "inclusive",
            "usage": {"input_tokens": inputs, "cached_input_tokens": 2,
                      "output_tokens": outputs, "reasoning_output_tokens": 1},
            "cost": {"actual": {"amount": "0.2", "currency": "USD"},
                     "estimated": {"amount": "0.3", "currency": "USD"}}}


class RouteTests(unittest.TestCase):
    def test_every_transition_reselects_preserving_authority_and_unknown_runtime(self):
        for phase in ('initial', 'delegate', 'retry', 'quota', 'resume'):
            spec = request()
            spec['phase'] = phase
            before = copy.deepcopy(spec)
            previous = routing.select_route(request())
            observed = {k: spec['routes'][0][k] for k in routing.CONTROLS} if phase != 'initial' else None
            receipt = routing.select_route(spec, observed, previous)
            self.assertEqual(receipt['requested']['id'], 'fallback')
            self.assertEqual(receipt['authorityRevision'], 'rev-2')
            self.assertEqual(receipt['nextCheck'], 'before native dispatch')
            self.assertEqual(receipt['constraints'], spec['constraints'])
            self.assertEqual(receipt['sourceRevision'], 'source-abc')
            if phase == 'initial':
                self.assertIn('observed_runtime', receipt['unknown'])
                self.assertIsNone(receipt['observed'])
            else:
                self.assertEqual(receipt['state'], 'verified')
            self.assertEqual(spec, before)

    def test_revocation_missing_control_spend_and_data_block(self):
        for key, value in [('authorized', False), ('available', None), ('authorityRevision', 'old'),
                           ('spendPool', 'paid'), ('dataClasses', []), ('estimatedCharge', '4'), ('spendUnit', 'USD'),
                           ('supported', {})]:
            spec = request()
            spec['routes'][0][key] = value
            self.assertEqual(routing.select_route(spec)['state'], 'blocked', key)
        for change in ({'currentRevision': 'old'}, {'nextCheck': None}):
            self.assertEqual(routing.select_route({**request(), **change})['state'], 'blocked')

    def test_fallback_and_tie_are_deterministic_observation_is_not_assumed(self):
        spec = request()
        preferred = {**spec['routes'][0], 'id': 'preferred', 'priority': 0, 'available': False}
        spec['routes'].append(preferred)
        self.assertEqual(routing.select_route(spec)['requested']['id'], 'fallback')
        preferred['available'] = True
        receipt = routing.select_route(spec, {'model': 'other'})
        self.assertEqual(receipt['requested']['id'], 'preferred')
        self.assertFalse(receipt['runtimeMatches'])
        self.assertEqual(receipt['state'], 'halted')
        spec['routes'][0]['priority'] = 0
        self.assertEqual(routing.select_route(spec)['requested']['id'], 'fallback')
        spec['routes'].reverse()
        self.assertEqual(routing.select_route(spec)['requested']['id'], 'fallback')


    def test_continuation_rejects_widened_scope_revision_check_and_unobserved_runtime(self):
        prior = routing.select_route(request())
        observed = {k: request()['routes'][0][k] for k in routing.CONTROLS}
        for phase in ('delegate', 'retry', 'quota', 'resume'):
            spec = request()
            spec['phase'] = phase
            self.assertEqual(routing.select_route(spec, observed)['state'], 'blocked')
            self.assertEqual(routing.select_route(spec, None, prior)['state'], 'halted')
            for key, value in [('sourceRevision', 'changed'), ('authorityRevision', 'rev-3'),
                               ('nextCheck', 'later')]:
                self.assertEqual(routing.select_route({**spec, key: value}, observed, prior)['state'], 'blocked')
            for key, value in [('spendPools', ['included', 'paid']), ('dataClasses', []),
                               ('maxSpend', '11'), ('spent', '6'), ('ownerRule', 'removed')]:
                changed = copy.deepcopy(spec)
                changed['constraints'][key] = value
                self.assertEqual(routing.select_route(changed, observed, prior)['state'], 'blocked', key)
            self.assertEqual(routing.select_route(spec, {'model': 'small'}, prior)['state'], 'halted')

    def test_invalid_constraint_collections_fail_with_value_error(self):
        for key in ('spendPools', 'dataClasses'):
            for invalid in (None, 'all', [None], [{}], [1]):
                spec = request()
                spec['constraints'][key] = invalid
                with self.assertRaises(ValueError):
                    routing.select_route(spec)

    def test_existing_runtime_cli_exercises_public_example(self):
        example = TOOLS.parent / 'examples/runtime-controls/route-request.json'
        result = subprocess.run([sys.executable, str(TOOLS / 'control_runtime.py'), 'route',
                                 '--request', str(example)], capture_output=True, text=True, check=True)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt['state'], 'selected')
        self.assertEqual(receipt['requested']['id'], 'engineering')

class UsageTests(unittest.TestCase):
    def test_partitioned_retry_and_child_are_charged_even_after_failure(self):
        root = event('root', 10, 5)
        retry = event('retry', 20, 8, kind='retry')
        retry.update(inputAccounting='partitioned', outputAccounting='partitioned', status='failed')
        child = event('child', 30, 7, kind='child')
        total = accounting.aggregate([root, retry, child, child])
        self.assertEqual(total['usage'], dict(input_tokens=62, cached_input_tokens=6,
                                             output_tokens=21, reasoning_output_tokens=3))
        self.assertEqual(total['cost']['actual'], {'amount': '0.6', 'currency': 'USD'})
        self.assertEqual(total['cost']['estimated']['amount'], '0.9')
        self.assertEqual(total['event_count'], 3)
        self.assertEqual((total['retry_events'], total['child_events']), (1, 1))

    def test_inclusive_parent_aggregate_charges_once(self):
        parent = event('all', 100, 40, ['root', 'retry', 'child'])
        rows = [event('root', 10, 5), event('retry', 20, 8, kind='retry'),
                event('child', 30, 7, kind='child'), parent]
        total = accounting.aggregate(rows)
        self.assertEqual(total['charged_events'], ['all'])
        self.assertEqual(total['usage']['input_tokens'], 100)
        self.assertEqual(total['cost']['actual']['amount'], '0.2')

    def test_overlap_cycle_and_conflicting_identity_never_publish_partial_total(self):
        child = event('child', 10, 5)
        for rows in ([event('a', 20, 7, ['child']), event('b', 30, 8, ['child']), child],
                     [event('a', 20, 7, ['b']), event('b', 30, 8, ['a'])],
                     [child, event('child', 11, 5)], [event('all', 20, 7, ['missing'])]):
            total = accounting.aggregate(rows)
            self.assertIsNone(total['usage']['input_tokens'])
            self.assertIsNone(total['cost']['actual']['amount'])
            self.assertTrue(total['unknown'])

    def test_unknown_semantics_missing_fields_and_mixed_money_stay_unknown(self):
        a, b = event('a', 20, 8), event('b', 30, 9)
        del a['inputAccounting']
        del b['usage']['reasoning_output_tokens']
        b['cost']['actual']['currency'] = 'EUR'
        total = accounting.aggregate([a, b])
        self.assertIsNone(total['usage']['input_tokens'])
        self.assertEqual(total['usage']['output_tokens'], 17)
        self.assertIsNone(total['usage']['reasoning_output_tokens'])
        self.assertIsNone(total['cost']['actual']['amount'])
        self.assertEqual(total['cost']['estimated']['amount'], '0.6')
        self.assertIsNone(accounting.aggregate([])['usage']['input_tokens'])

    def test_inclusive_totals_survive_unknown_subsets_partitioned_does_not(self):
        row = event('api-response', 200, 80)
        del row['usage']['cached_input_tokens']
        del row['usage']['reasoning_output_tokens']
        result = accounting.aggregate([row])['usage']
        self.assertEqual(result, {'input_tokens': 200, 'output_tokens': 80,
                                 'cached_input_tokens': None, 'reasoning_output_tokens': None})
        row.update(inputAccounting='partitioned', outputAccounting='partitioned')
        result = accounting.aggregate([row])['usage']
        self.assertIsNone(result['input_tokens'])
        self.assertIsNone(result['output_tokens'])

    def test_native_sidecar_and_comparison_use_operation_totals(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'operation-usage.json').write_text(json.dumps([event('retry', 40, 15, kind='retry')]))
            # Run with the script's normal import environment, also testing its
            # callable sidecar entry rather than constructing the summary here.
            code = "import importlib.util,json,pathlib; s=importlib.util.spec_from_file_location('bench','tools/codex-bench.py'); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); print(json.dumps(m.collect_operation_usage(pathlib.Path(__import__('sys').argv[1]))))"
            completed = subprocess.run([sys.executable, '-c', code, str(root)], cwd=TOOLS.parent,
                                       env={**__import__('os').environ, 'PYTHONPATH': str(TOOLS)},
                                       capture_output=True, text=True, check=True)
            summary = json.loads(completed.stdout)
            compare = load('bench-compare')
            metrics = {'operation_usage': summary, 'usage': dict.fromkeys(accounting.FIELDS, 999),
                       'per_turn_usage': [{}]}
            self.assertEqual(compare.tok(metrics), (40, 2, 15, 1))
            self.assertEqual(compare.recorded_cost(metrics, 'actual'), '0.2 USD')
            self.assertEqual(compare.recorded_cost(metrics, 'estimated'), '0.3 USD')


if __name__ == '__main__':
    unittest.main()
