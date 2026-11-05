"""Calibrate the Firestone adapter's rules against local HDT Power.log replays.

Two measurements, one pass:
- option/target/sub-option error semantics (where INVALID really occurs);
- the adapter's selection inference (infer_action + select_option) against SendOption.
The HDT event stream is normalized into the same items the adapter builds from XML.
"""
from __future__ import annotations

import argparse
import json
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from pathlib import Path

from src.card_db import CardDatabase
from .firestone_adapter import infer_action, select_option
from .log_parser import parse_power_log_lines
from .replay_reader import DEFAULT_REPLAY_DIR, _iter_decoded_log_lines


def _close_packet(packet, counts):
    """Firestone writes NONE and INVALID as -1; record where INVALID actually occurs."""
    if packet is None:
        return
    if packet['end_turn'] == 'INVALID':
        counts['packets_end_turn_invalid'] += 1
        if packet['power_none']:
            counts['packets_end_turn_invalid_with_power_none'] += 1
    elif packet['end_turn'] == 'NONE':
        counts['packets_end_turn_none'] += 1


def _entity_id(ref):
    ref = ref or {}
    return ref.get('id') or (1 if ref.get('name') == 'GameEntity' else 0)


class _Items:
    """Collects post-SendOption events as adapter items: leading tags, then the first block."""

    def __init__(self):
        self.items, self.block, self.depth, self.done = [], None, 0, False

    def feed(self, event):
        if self.done:
            return
        kind, data = event.event_type, event.data
        if self.block is not None:
            if kind == 'BLOCK_START':
                self.depth += 1
            elif kind == 'BLOCK_END':
                if self.depth == 0:
                    self.items.append(self.block)
                    self.done = True
                else:
                    self.depth -= 1
            elif kind == 'TAG_CHANGE' and self.depth == 0:
                self.block[5].append((_entity_id(data.get('entity')), data.get('tag'), data.get('value')))
            return
        if kind == 'TAG_CHANGE':
            self.items.append(('tag', _entity_id(data.get('entity')), data.get('tag'), data.get('value')))
        elif kind == 'BLOCK_START':
            self.block = ('block', data.get('block_type'), _entity_id(data.get('entity')),
                          _entity_id(data.get('target')) or None, str(data.get('sub_option', -1)), [])
        else:
            self.items.append(('other', kind))
            self.done = True

    def result(self):
        return self.items + ([self.block] if self.block is not None and not self.done else [])


def _play_kind(ref, db):
    card = db.get_by_id(ref.get('cardId', ''))
    card_type = int(card.card_type) if card else 0
    zone = ref.get('zone')
    if zone == 'HAND' and card_type in (5, 7):
        return False, True
    if zone == 'HAND' and card_type in (4, 39):
        return True, True
    if zone == 'PLAY' and card_type in (10, 39):
        return False, True
    return False, False


def _score(pending, counts, db):
    options_xml, chosen, refs, collector = pending
    counts['infer:packets'] += 1
    action, reason = infer_action(collector.result())
    if reason:
        counts['infer:reason:' + reason] += 1
        return
    positioned = False
    if action['kind'] == 'PLAY':
        ref = next((refs[i] for i, o in enumerate(options_xml.findall('Option'))
                    if o.get('type') == '3' and int(o.get('entity')) == action['entity']), {})
        positioned, admitted = _play_kind(ref, db)
        if not admitted:
            counts['infer:reason:action_type_unverified'] += 1
            return
        label = 'PLAY_positioned' if positioned else 'PLAY'
    else:
        label = 'END_TURN'
    selection, reason = select_option(options_xml, action, positioned)
    if reason:
        counts['infer:reason:' + reason] += 1
        return
    group = 'targeted' if options_xml.find('.//Target') is not None else 'untargeted'
    expected = (chosen.get('selected_option'), chosen.get('selected_target') or None,
                chosen.get('selected_sub_option'), chosen.get('selected_position'))
    actual = (selection['option_id'], selection['target_id'], selection['sub_option_id'], selection['position'])
    key = f'infer:{group}:{label}'
    counts[key + (':match' if actual == expected else ':mismatch')] += 1
    for field, a, b in zip(('option', 'target', 'sub_option', 'position'), actual, expected):
        if a != b:
            counts[f'{key}:mismatch_{field}'] += 1


def calibrate(directory: Path):
    counts = Counter()
    db = CardDatabase(auto_load=True)
    for path in sorted(directory.glob('*.hdtreplay')):
        try:
            with zipfile.ZipFile(path) as archive, archive.open('output_log.txt') as log:
                options = None
                refs = []
                current = None
                pending = None
                packet = None
                for event in parse_power_log_lines(_iter_decoded_log_lines(log)):
                    data = event.data
                    if event.event_type == 'OPTIONS_START':
                        _close_packet(packet, counts)
                        packet = {'end_turn': None, 'power_none': 0}
                        if pending is not None:
                            _score(pending, counts, db)
                            pending = None
                    elif event.event_type == 'OPTION' and packet is not None:
                        error = data.get('error')
                        kind = 'END_TURN' if data.get('option_type') == 'END_TURN' else 'POWER'
                        bucket = error if error in ('NONE', 'INVALID') else 'REQ'
                        counts[f'error:option:{kind}:{bucket}'] += 1
                        if kind == 'END_TURN':
                            packet['end_turn'] = error
                        elif error == 'NONE':
                            packet['power_none'] += 1
                        if kind == 'POWER' and error == 'INVALID':
                            counts['error:option:POWER:INVALID:' + path.name] += 1
                    elif event.event_type in ('OPTION_TARGET', 'OPTION_SUB_OPTION'):
                        error = data.get('error')
                        kind = 'target' if event.event_type == 'OPTION_TARGET' else 'sub_option'
                        counts[f'error:{kind}:' + (error if error in ('NONE', 'INVALID') else 'REQ')] += 1
                    if pending is not None and event.event_type != 'OPTIONS_START':
                        pending[3].feed(event)

                    # Mirror of the Firestone XML Options packet (errors collapsed to -1 as Firestone does).
                    if event.event_type == 'OPTIONS_START':
                        options = ET.Element('Options', {'id': str(data.get('options_id', 0))})
                        current = None
                        refs = []
                    elif event.event_type == 'OPTION' and options is not None:
                        error = data.get('error')
                        refs.append(data.get('main_entity', {}))
                        current = ET.SubElement(options, 'Option', {
                            'index': str(data['option_id']),
                            'type': '2' if data.get('option_type') == 'END_TURN' else '3',
                            'entity': str(data.get('main_entity', {}).get('id') or 0),
                            'error': '-1' if error in ('NONE', 'INVALID') else '1'})
                    elif event.event_type in ('OPTION_TARGET', 'OPTION_SUB_OPTION') and current is not None:
                        tag = 'Target' if event.event_type == 'OPTION_TARGET' else 'SubOption'
                        ET.SubElement(current, tag, {'index': '0', 'entity': str(data.get('entity', {}).get('id') or 0)})
                    elif event.event_type == 'SEND_OPTION' and options is not None:
                        pending = (options, data, refs, _Items())
                        options = None
                if pending is not None:
                    _score(pending, counts, db)
                _close_packet(packet, counts)
                counts['games_read'] += 1
        except (OSError, KeyError, zipfile.BadZipFile, UnicodeError):
            counts['games_failed'] += 1
    return dict(sorted(counts.items()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, default=DEFAULT_REPLAY_DIR)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    report = calibrate(args.directory)
    text = json.dumps(report, indent=2) + '\n'
    if args.output:
        args.output.write_text(text, encoding='utf-8')
    print(text)
