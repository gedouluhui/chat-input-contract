"""Pure snapshot validation and comparison; no tokenizer dependency or I/O."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re

from .errors import ContractError

MAX_CASES = 256
MAX_CHARS = 1_000_000
MAX_SEQUENCE = 262_144
MAX_TOTAL_IDS = 1_000_000
MAX_MESSAGES = 1_024
MAX_CONTENT_PARTS = 256
MAX_TOOL_CALLS = 256
HASH = re.compile(r'[0-9a-f]{64}\Z')
OPTIONS = {'route', 'add_special_tokens', 'add_generation_prompt', 'continue_final_message'}
CASE_KEYS = {'id', 'messages_sha256', 'rendered_text', 'input_ids', 'tokens',
             'direct_ids', 'unprocessed_ids', 'postprocessed_ids'}
CASE_KEYS_V2 = CASE_KEYS | {'messages'}
V1_PRODUCERS = {'chat-input-contract/0.1.0', 'chat-input-contract/0.2.0',
                'chat-input-contract/0.2.1', 'chat-input-contract/0.2.2'}
V2_PRODUCER = 'chat-input-contract/0.2.2'


def require(condition, message='Invalid snapshot structure.', code='INVALID_SNAPSHOT'):
    if not condition:
        raise ContractError(code, message)


def exact_keys(value, keys, code='INVALID_SNAPSHOT'):
    require(type(value) is dict and set(value) == set(keys), 'Unexpected object fields.', code)


def text(value, *, nonempty=False):
    if type(value) is not str or (nonempty and not value):
        return False
    try:
        value.encode('utf-8')
    except UnicodeError:
        return False
    return True


def canonical_digest(value):
    """Fingerprint the exact JSON value, independently of object key order."""
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False,
                     sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError('Non-finite JSON number')


def _finite_float(value):
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError('Non-finite JSON exponent')
    return parsed


def _arguments_object(value):
    try:
        parsed = json.loads(value, object_pairs_hook=_unique_pairs,
                            parse_constant=_reject_constant, parse_float=_finite_float)
    except (ValueError, RecursionError):
        return False
    return type(parsed) is dict


def _content_size(content, code, *, allow_none=False):
    if content is None and allow_none:
        return 0
    if text(content):
        return len(content)
    require(type(content) is list and bool(content), 'Expected text or a typed content array.', code)
    require(len(content) <= MAX_CONTENT_PARTS, 'Content-part budget exceeded.', 'BUDGET_EXCEEDED')
    total = 0
    for part in content:
        require(type(part) is dict and 'type' in part, 'Invalid typed content part.', code)
        if part['type'] == 'text':
            exact_keys(part, {'type', 'text'}, code)
            require(text(part['text']), 'Text content parts must contain UTF-8 text.', code)
            total += len(part['text'])
        elif part['type'] == 'image_url':
            exact_keys(part, {'type', 'image_url'}, code)
            image = part['image_url']
            require(type(image) is dict and set(image) in ({'url'}, {'url', 'detail'}),
                    'Invalid image URL content part.', code)
            require(text(image['url'], nonempty=True) and '\x00' not in image['url'],
                    'Image URL must be nonempty text.', code)
            if 'detail' in image:
                require(image['detail'] in ('auto', 'low', 'high'), 'Invalid image detail setting.', code)
            total += len(image['url'])
        else:
            require(False, 'Unsupported typed content part.', code)
        require(total <= MAX_CHARS, 'Message character budget exceeded.', 'BUDGET_EXCEEDED')
    return total


def validate_messages(messages, code='INVALID_MANIFEST', *, rich=True):
    """Validate v1 text messages or v2 typed/tool-call conversations.

    Tool responses must match a preceding assistant call exactly once, and all
    calls must be resolved before another non-tool turn or the case ends.
    """
    require(type(messages) is list and bool(messages), 'Messages must be nonempty.', code)
    if not rich:
        total = 0
        for message in messages:
            exact_keys(message, {'role', 'content'}, code)
            require(message['role'] in ('system', 'user', 'assistant'), 'Unsupported message role.', code)
            require(text(message['content']), 'Only text messages are supported.', code)
            total += len(message['content'])
            require(total <= MAX_CHARS, 'Message character budget exceeded.', 'BUDGET_EXCEEDED')
        return total

    require(len(messages) <= MAX_MESSAGES, 'Message budget exceeded.', 'BUDGET_EXCEEDED')
    pending: set = set()
    seen_calls = set()
    total = 0
    for message in messages:
        require(type(message) is dict and 'role' in message, 'Invalid message object.', code)
        role = message['role']
        require(role in ('system', 'user', 'assistant', 'tool'), 'Unsupported message role.', code)
        if role == 'tool':
            require(set(message) in ({'role', 'content', 'tool_call_id'},
                                     {'role', 'content', 'tool_call_id', 'name'}),
                    'Invalid tool message fields.', code)
            call_id = message['tool_call_id']
            require(text(call_id, nonempty=True) and len(call_id) <= 128,
                    'Invalid tool call identifier.', code)
            require(call_id in pending, 'Tool response does not match a pending call.', code)
            pending.remove(call_id)
            if 'name' in message:
                require(text(message['name'], nonempty=True) and len(message['name']) <= 128,
                        'Invalid tool name.', code)
                total += len(message['name'])
            total += _content_size(message['content'], code)
        else:
            allowed = {'role', 'content'} if role != 'assistant' else {'role', 'content', 'tool_calls'}
            require(set(message) <= allowed and {'role', 'content'} <= set(message),
                    'Invalid message fields.', code)
            calls = message.get('tool_calls')
            if 'tool_calls' in message:
                require(role == 'assistant' and not pending,
                        'Tool calls cannot overlap unresolved calls.', code)
                require(type(calls) is list and bool(calls), 'Tool calls must be a nonempty array.', code)
                require(len(calls) <= MAX_TOOL_CALLS, 'Tool-call budget exceeded.', 'BUDGET_EXCEEDED')
                call_ids = set()
                for call in calls:
                    exact_keys(call, {'id', 'type', 'function'}, code)
                    require(text(call['id'], nonempty=True) and len(call['id']) <= 128,
                            'Invalid tool call identifier.', code)
                    require(call['id'] not in call_ids, 'Duplicate tool call identifier.', code)
                    require(call['id'] not in seen_calls, 'Duplicate tool call identifier.', code)
                    call_ids.add(call['id'])
                    seen_calls.add(call['id'])
                    require(call['type'] == 'function', 'Only function tool calls are supported.', code)
                    exact_keys(call['function'], {'name', 'arguments'}, code)
                    require(text(call['function']['name'], nonempty=True) and
                            len(call['function']['name']) <= 128, 'Invalid tool function name.', code)
                    arguments = call['function']['arguments']
                    require(text(arguments), 'Tool arguments must be a JSON object string.', code)
                    require(len(arguments) <= MAX_CHARS, 'Message character budget exceeded.', 'BUDGET_EXCEEDED')
                    require(_arguments_object(arguments),
                            'Tool arguments must be a finite JSON object string.', code)
                    total += len(call['id']) + len(call['function']['name']) + len(arguments)
                pending = call_ids
            else:
                require(not pending, 'Unresolved tool calls precede this message.', code)
            total += _content_size(message['content'], code, allow_none=bool(calls))
        require(total <= MAX_CHARS, 'Message character budget exceeded.', 'BUDGET_EXCEEDED')
    require(not pending, 'Tool calls must have matching responses.', code)
    return total


def validate_options(options, code='INVALID_SNAPSHOT'):
    exact_keys(options, OPTIONS, code)
    require(options['route'] in ('direct', 'render_then_encode'), 'Unknown capture route.', code)
    for key in OPTIONS - {'route'}:
        require(type(options[key]) is bool, 'Options must be booleans.', code)
    require(not (options['add_generation_prompt'] and options['continue_final_message']),
            'Generation and continuation are mutually exclusive.', code)
    require(not (options['route'] == 'direct' and options['add_special_tokens']),
            'Direct capture cannot enable extra special tokens.', code)


def validate_snapshot(snapshot: dict) -> None:
    exact_keys(snapshot, {'schema_version', 'producer', 'runtime', 'artifacts', 'options', 'cases'})
    # Check version field types before structure, but decide support only after
    # the complete version-shaped snapshot has passed validation.
    require(type(snapshot['schema_version']) is int)
    version = snapshot['schema_version']
    require(text(snapshot['producer'], nonempty=True) and len(snapshot['producer']) <= 128)
    exact_keys(snapshot['runtime'], {'transformers', 'tokenizers', 'jinja2'})
    require(all(text(v, nonempty=True) and len(v) <= 128 for v in snapshot['runtime'].values()))
    exact_keys(snapshot['artifacts'], {'tokenizer_sha256', 'template_sha256', 'vocabulary_sha256'})
    require(all(type(v) is str and HASH.fullmatch(v) for v in snapshot['artifacts'].values()),
            'Invalid artifact fingerprint.')
    validate_options(snapshot['options'])
    cases = snapshot['cases']
    require(type(cases) is list and bool(cases), 'At least one case is required.')
    require(len(cases) <= MAX_CASES, 'Case budget exceeded.', 'BUDGET_EXCEEDED')
    seen, total, message_total = set(), 0, 0
    for case in cases:
        exact_keys(case, CASE_KEYS_V2 if version == 2 else CASE_KEYS)
        ident = case['id']
        require(text(ident, nonempty=True) and len(ident) <= 128, 'Invalid case identifier.')
        require(ident not in seen, 'Duplicate case identifier.')
        seen.add(ident)
        require(type(case['messages_sha256']) is str and HASH.fullmatch(case['messages_sha256']),
                'Invalid input fingerprint.')
        if version == 2:
            message_total += validate_messages(case['messages'], 'INVALID_SNAPSHOT')
            require(message_total <= MAX_CHARS, 'Message character budget exceeded.', 'BUDGET_EXCEEDED')
            require(canonical_digest(case['messages']) == case['messages_sha256'],
                    'Message fingerprint does not match the recorded messages.')
        require(text(case['rendered_text']), 'Rendered text must be UTF-8 text.')
        require(len(case['rendered_text']) <= MAX_CHARS, 'Render budget exceeded.', 'BUDGET_EXCEEDED')
        for key in ('input_ids', 'direct_ids', 'unprocessed_ids', 'postprocessed_ids'):
            seq = case[key]
            require(type(seq) is list, 'Token IDs must be a list.')
            require(len(seq) <= MAX_SEQUENCE, 'Token sequence budget exceeded.', 'BUDGET_EXCEEDED')
            require(all(type(v) is int and 0 <= v <= 2**32-1 for v in seq),
                    'Token IDs must be unsigned integers, not booleans or floats.')
        tokens = case['tokens']
        require(type(tokens) is list and len(tokens) == len(case['input_ids']))
        require(all(text(v) for v in tokens), 'Token spellings must be UTF-8 text.')
        require(sum(len(v) for v in tokens) <= MAX_CHARS, 'Spelling budget exceeded.', 'BUDGET_EXCEEDED')
        options = snapshot['options']
        source = ('direct_ids' if options['route'] == 'direct' else
                  'postprocessed_ids' if options['add_special_tokens'] else 'unprocessed_ids')
        require(case['input_ids'] == case[source], 'Selected IDs disagree with the recorded route.')
        total += len(case['input_ids'])
        require(total <= MAX_TOTAL_IDS, 'Total token budget exceeded.', 'BUDGET_EXCEEDED')
    supported = ((version == 1 and snapshot['producer'] in V1_PRODUCERS) or
                 (version == 2 and snapshot['producer'] == V2_PRODUCER))
    require(supported, 'Snapshot version is structurally valid but unsupported.', 'UNSUPPORTED_VERSION')


def first_difference(a, b):
    for index, (left, right) in enumerate(zip(a, b, strict=False)):
        if left != right:
            return index
    return None if len(a) == len(b) else min(len(a), len(b))


def compare_snapshots(baseline: dict, candidate: dict, *, include_content: bool = False) -> dict:
    """Compare a declared baseline. Drift is not a model-quality verdict."""
    require(type(include_content) is bool, 'include_content must be boolean.')
    validate_snapshot(baseline)
    validate_snapshot(candidate)
    provenance = []
    for section in ('runtime', 'artifacts', 'options'):
        for key in sorted(baseline[section]):
            a, b = baseline[section][key], candidate[section][key]
            if a != b:
                provenance.append({'field': f'{section}.{key}', 'baseline': str(a), 'candidate': str(b)})
    left = {c['id']: c for c in baseline['cases']}
    right = {c['id']: c for c in candidate['cases']}
    intent_changed = any(baseline['options'][k] != candidate['options'][k]
                         for k in ('add_generation_prompt', 'continue_final_message'))
    vocab_changed = baseline['artifacts']['vocabulary_sha256'] != candidate['artifacts']['vocabulary_sha256']
    summary = {'total': 0, 'match': 0, 'drift': 0, 'incomparable': 0}
    results = []
    for ident in sorted(left.keys() | right.keys()):
        a, b = left.get(ident), right.get(ident)
        stages = []
        if a is None or b is None:
            stages.append('MISSING_CASE')
            status = 'incomparable'
        elif a['messages_sha256'] != b['messages_sha256']:
            stages.append('INPUT_CHANGED')
            status = 'incomparable'
        elif intent_changed:
            stages.append('INTENT_CHANGED')
            status = 'incomparable'
        else:
            if vocab_changed:
                stages.append('VOCABULARY_CHANGED')
            if a['rendered_text'] != b['rendered_text']:
                stages.append('RENDER_CHANGED')
            if a['unprocessed_ids'] != b['unprocessed_ids']:
                stages.append('TOKENIZATION_CHANGED')
            if a['input_ids'] != b['input_ids']:
                if (a['rendered_text'] == b['rendered_text'] and a['unprocessed_ids'] == b['unprocessed_ids']
                        and all(c['direct_ids'] == c['unprocessed_ids'] for c in (a, b))):
                    stages.append('POSTPROCESSING_CHANGED')
                else:
                    stages.append('TOKENS_CHANGED')
            if any(c['direct_ids'] != c['unprocessed_ids'] for c in (a, b)):
                stages.append('ROUTE_INCONSISTENCY')
            if a['tokens'] != b['tokens']:
                stages.append('TOKEN_SPELLING_CHANGED')
            status = 'drift' if stages else 'match'
        lengths = {}
        for side, c in (('baseline', a), ('candidate', b)):
            lengths[f'{side}_chars'] = None if c is None else len(c['rendered_text'])
            lengths[f'{side}_tokens'] = None if c is None else len(c['input_ids'])
        row = {'id': ident, 'status': status, 'stages': stages, 'lengths': lengths,
               'first_char_difference': first_difference(a['rendered_text'], b['rendered_text']) if a and b else None,
               'first_token_difference': first_difference(a['input_ids'], b['input_ids']) if a and b else None}
        if include_content:
            row['content'] = {}
            for side, c in (('baseline', a), ('candidate', b)):
                if c is None:
                    row['content'][side] = None
                    continue
                exported = {key: copy.deepcopy(c[key]) for key in ('rendered_text', 'input_ids', 'tokens')}
                if 'messages' in c:
                    exported['messages'] = copy.deepcopy(c['messages'])
                row['content'][side] = exported
        results.append(row)
        summary['total'] += 1
        summary[status] += 1
    overall = 'incomparable' if summary['incomparable'] else 'drift' if summary['drift'] else 'match'
    return {'schema_version': 1, 'status': overall, 'summary': summary,
            'provenance_changes': provenance, 'case_results': results}
