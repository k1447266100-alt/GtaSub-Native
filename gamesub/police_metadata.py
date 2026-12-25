"""Read verified radio metadata and project reported facts into HUD interface 1.

This is downstream of acoustic confirmation. Context glosses are report labels,
never verbatim subtitles. Numeric dispatch IDs and speech-context IDs stay separate.
"""
from copy import deepcopy
from functools import lru_cache
import json
import re
from math import isfinite
from pathlib import Path
import sqlite3

from .police_clothing import clothing_update, merge_clothing
from .police_support import support_update


VERIFIED = {'verified_event', 'verified_speech_context', 'verified_grammar_no_event_id'}
ROLES = {'dispatch_central': 'dispatcher', 'dispatch_heli': 'air_dispatch',
         'police_radio': 'officer'}

# These native descriptors do not identify a single paint hue.
COLOR_DESCRIPTORS = {'branded', 'wrapped', 'multi-colored', 'brightly colored',
                     'dark colored', 'light colored'}


# Verified support units from the native rule tables. Individual patrol call
# signs (6-9-1, T2-1, ...) are not support elements and would flood the HUD.
SUPPORT_UNIT_NAMES = {
    '警力', '增援', '地面警力', '地面支援', '支援', '快速响应单位', '掩护支援',
    '战术单位', '战术支援', '特警', 'SWAT', '国安局', 'NOOSE', '军方', '军方支援',
    '军方增援', '军事支援', '装甲单位', '坦克支援', '狙击单位', '狙击手', '狙击组',
    '绳降单位', '空中单位', '空中支援', '空中一号', '空中二号', 'Air One', 'Air Two',
    '警犬', '警犬单位', '水上单位', '水警', '海岸警卫队', '消防', '消防救援', '急救',
    '兽医', '谈判人员', '鉴证人员', '拖车', '路障',
}
SUPPORT_UNIT_ALIASES = {'SWAT': '特警', 'NOOSE': '国安局',
                        'Air One': '空中一号', 'Air Two': '空中二号'}
SUPPORT_STAGES = {'ordered', 'requested', 'authorized', 'expected', 'dispatched',
                  'en_route', 'arriving', 'on_scene', 'deploying', 'reported',
                  'unavailable', 'withdrawing', 'withdrawn', 'returning', 'refueling'}
GENERIC_UNITS = {'警力', '增援'}
STAGE_PROGRESS = {'requested': 0, 'ordered': 1, 'expected': 2, 'authorized': 3,
                  'dispatched': 4, 'en_route': 5, 'arriving': 6, 'on_scene': 7,
                  'deploying': 8, 'reported': 9, 'refueling': 10,
                  'unavailable': 11, 'withdrawing': 12, 'returning': 13, 'withdrawn': 14}


def _effect_deployment(document):
    """Read the curated support state instead of guessing it from rule titles.

    The rule-name table only covers a handful of dispatch lines, so calls such
    as "Air unit is on the way" produced no support state at all, and units on
    the card had no way to reach a leaving/withdrawn phase.
    """
    picks = []
    for effect in (document.get('ui_annotation') or {}).get('effects') or []:
        if effect.get('target') != 'deployment' or effect.get('operation') != 'set':
            continue
        values = effect.get('values') or {}
        unit = (values.get('unit') or '').strip()
        stage = (values.get('stage') or '').strip()
        if unit not in SUPPORT_UNIT_NAMES or stage not in SUPPORT_STAGES:
            continue
        item = dict(unit=SUPPORT_UNIT_ALIASES.get(unit, unit), stage=stage)
        label = values.get('label')
        if isinstance(label, str) and label.strip():
            item['label'] = label.strip()
        picks.append(item)
    if not picks:
        return None
    if len({p['unit'] for p in picks}) > 1:
        # "Ground units deployed. Air unit returning to base." keeps the one
        # support element that is not just generic manpower.
        specific = [p for p in picks if p['unit'] not in GENERIC_UNITS]
        if len({p['unit'] for p in specific}) != 1:
            return None
        picks = specific
    return max(picks, key=lambda p: STAGE_PROGRESS[p['stage']])

def _vehicle_name(text):
    """Remove the grammar's article/measure word, retaining the actual name."""
    text = text.strip()
    inside = text.startswith('在一')
    text = re.sub(r'^(?:驾驶|在)?一[辆架艘台]', '', text)
    if inside:
        text = text.removesuffix('内')
    return re.sub(r'^(?:(?:driving|in) )?(?:an? )?', '', text, flags=re.I)


def _mobility_description(fact):
    name = fact.get('model') or fact.get('vehicleClass') or {
        'foot': '徒步', 'motorcycle': '摩托车', 'bicycle': '自行车',
        'aircraft': '航空器', 'boat': '船只'}.get(fact.get('mode'), '未知车辆')
    qualifiers = [fact.get('modifier', '')]
    if fact.get('colorKey') in COLOR_DESCRIPTORS:
        qualifiers.append(fact.get('colorLabel', ''))
    if fact.get('model'):
        qualifiers.append(fact.get('era', ''))
    return ' · '.join(v for v in (*qualifiers, name) if v)


def _effect_mobility(document):
    """Cues without native vehicle slots can still change the vehicle.

    "Suspect just jacked a police cruiser." carries no grammar parameters, but
    ui_annotation says mobility/replace vehicleClass=警用车辆. Native projection
    alone leaves the card on the old car (or empty), so read the effect.
    """
    ui = document.get('ui_annotation') or {}
    for eff in ui.get('effects') or []:
        if (eff.get('target') or '').strip() != 'mobility':
            continue
        if (eff.get('operation') or 'replace').strip().lower() not in ('replace', 'set', 'update'):
            continue
        values = eff.get('values') or {}
        mob = dict(mode='car', newVehicle=True)
        cls = (values.get('vehicleClass') or '').strip()
        if cls:
            mob['vehicleClass'] = cls
            mob['vehicleClassKey'] = ((values.get('vehicleClassKey') or '').strip().lower() or cls.lower())
        mode = (values.get('mode') or '').strip().lower()
        if mode and mode not in ('unknown', ''):
            mob['mode'] = mode
        color = (values.get('colorLabel') or values.get('color') or '').strip()
        if color:
            mob['colorLabel'] = color
            mob['colorKey'] = (values.get('colorKey') or color).strip().lower()
        if not any(mob.get(k) for k in ('vehicleClass', 'model')):
            continue
        mob['description'] = _mobility_description(mob)
        return mob
    return None


EFFECT_FALLBACK_TARGETS = ('wantedPhase', 'visual', 'threat', 'suspects')
VISUAL_STATES = ('visual', 'regained', 'lost', 'reported', 'suspected')
PHASE_STATES = ('heat', 'pursuit', 'reported', 'responding', 'visual_lost', 'inactive')
APPEARANCE_RANK = {'suspect_a': 0, 'suspect_b': 1, 'suspect_c': 2, 'suspect_single': 3}
APPEARANCE_SUBJECT_ALIASES = {
    'suspect_1': 'suspect_a', 'suspect_2': 'suspect_b', 'suspect_3': 'suspect_c',
    'A': 'suspect_a', 'B': 'suspect_b', 'C': 'suspect_c',
}


def _normalize_subject_id(value):
    subject = str(value or '').strip() or 'unattributed'
    return APPEARANCE_SUBJECT_ALIASES.get(subject, subject)


def _effect_appearances(document):
    """Per-subject appearance effects; keep subjectId instead of collapsing to one."""
    out = []
    for eff in (document.get('ui_annotation') or {}).get('effects') or []:
        if (eff.get('target') or '') != 'appearance':
            continue
        values = eff.get('values') or {}
        if not isinstance(values, dict):
            continue
        subject = _normalize_subject_id(values.get('subjectId'))
        parts = []
        attrs = values.get('attributes')
        if isinstance(attrs, dict):
            for val in attrs.values():
                desc = val.get('description') if isinstance(val, dict) else val
                desc = str(desc or '').strip()
                if desc and desc not in parts:
                    parts.append(desc)
        if not parts:
            desc = str(values.get('description') or '').strip()
            if desc:
                parts.append(desc)
        if not parts:
            continue
        item = dict(subjectId=subject, description=' · '.join(parts))
        if isinstance(attrs, dict) and attrs:
            item['attributes'] = attrs
        out.append(item)
    return out


def _appearance_subject(confirmed, rules, effect_apps):
    attributed = []
    for app in effect_apps:
        subject = _normalize_subject_id(app.get('subjectId'))
        if subject != 'unattributed' and subject not in attributed:
            attributed.append(subject)
    if len(attributed) == 1:
        return attributed[0]
    if len(attributed) > 1:
        return 'unattributed'
    parameters = [p for p in confirmed.get('parameters', [])
                  if p.get('value_basis') == 'verified_original_grammar_expansion']
    subjects = set()
    for marker, key in (('first suspect', 'suspect_a'), ('second suspect', 'suspect_b'),
                        ('third suspect', 'suspect_c')):
        if any(str(p.get('slot_name') or '').startswith(marker) for p in parameters):
            subjects.add(key)
    if len(subjects) == 1:
        return next(iter(subjects))
    if any(p.get('slot_name') == 'additional suspect is' for p in parameters):
        return 'additional_unassigned'
    if any(r.startswith('dispatch: singular suspect description') for r in rules):
        return 'suspect_single'
    return 'unattributed'


def merge_appearances(previous, updates, stamp):
    """Keep one current appearance per subject; later reports only replace that subject."""
    old = [deepcopy(p) for p in (previous or []) if isinstance(p, dict)]
    if isinstance(updates, dict):
        updates = [updates]
    for update in updates or []:
        if not isinstance(update, dict) or not str(update.get('description') or '').strip():
            continue
        subject = _normalize_subject_id(update.get('subjectId'))
        item = deepcopy(update)
        item['subjectId'] = subject
        item['updatedAt'] = stamp
        idx = next((i for i, p in enumerate(old)
                    if _normalize_subject_id(p.get('subjectId')) == subject), None)
        if idx is None:
            old.append(item)
        else:
            old[idx] = item
    old.sort(key=lambda p: APPEARANCE_RANK.get(_normalize_subject_id(p.get('subjectId')), 99))
    return old


def _effect_fallback(document, result):
    """Fill HUD rows the native rules left empty, but only from verified effects.

    A big share of cues ("Reports of a fugitive in Ambrosia, possibly our
    suspect." / "9-1-1 caller says there's someone walking around with a
    weapon") carry no rule the projection knows, only ui_annotation effects.
    Those were dropped, so the card stayed empty or never appeared. Native
    projection still wins: this only fills targets it did not produce.
    """
    ui = document.get('ui_annotation') or {}
    for eff in ui.get('effects') or []:
        target = (eff.get('target') or '').strip()
        if target not in EFFECT_FALLBACK_TARGETS or target in result:
            continue
        values = eff.get('values') or {}
        item = {k: v for k, v in values.items()
                if isinstance(v, (str, bool, int, float)) and str(v).strip()}
        if not item:
            continue
        state = str(item.get('state') or '').strip()
        if target == 'wantedPhase' and state not in PHASE_STATES:
            continue
        if target == 'visual' and state not in VISUAL_STATES:
            continue
        if target == 'threat' and not item.get('label'):
            continue
        if target == 'majorEvent' and not item.get('label'):
            continue
        result[target] = item


def _important_alert(report):
    """Short, explicit alerts; ordinary reports remain in the normal captions.

    警员倒地 / 受伤按用户要求不再弹，红色事件条留给主力支援单位。
    """
    return None


# 红色重大事件条只给这四类主力单位：特警、警犬、路障、空中支援。
# 库里的播报大多只有「出动 / 在路上」，真正写明到场的不多，所以按「出动」报，
# 一个案子每个单位只弹一次（由 PoliceState.apply 去重），后续变化看卡片芯片。
RED_EVENT_UNITS = {
    '特警': '特警出动', '战术单位': '战术单位', '战术支援': '战术单位',
    '警犬': '警犬出动', '警犬单位': '警犬出动',
    '路障': '路障部署',
    '空中单位': '空中支援出动', '空中支援': '空中支援出动',
    '空中一号': '空中支援出动', '空中二号': '空中支援出动',
}
RED_EVENT_DEAD_STAGES = ('withdrawing', 'withdrawn', 'returning', 'refueling', 'unavailable')


def project(document):
    """An audio shared by several rules contributes only facts common to all."""
    c = document.get('confirmed', {})
    names = {e['native_rule_name'] for e in c.get('events', []) if e.get('native_rule_name')}
    names.update(e['native_rule_name'] for e in c.get('grammar_expansions', []) if e.get('native_rule_name'))
    if len(names) <= 1:
        return _project_rule(document)
    alternatives = []
    for name in sorted(names):
        selected = dict(c)
        for key in ('events', 'grammar_expansions'):
            selected[key] = [e for e in c.get(key, []) if e.get('native_rule_name') == name]
        alternatives.append(_project_rule(dict(document, confirmed=selected)))
    return {k: v for k, v in alternatives[0].items() if all(a.get(k) == v for a in alternatives[1:])}


def _effect_only(document):
    """Projection for cues whose metadata never got a verified rule.

    Unit acknowledgements ("Roger. In the air and on our way.") are stored as
    unlinked_resource_subtitle, but their ui_annotation still records the
    deployment. Dropping those left the air chip stuck on 在途 while the unit
    was already airborne. Only effects that the HUD can show are projected.
    """
    result = {}
    deployment = _effect_deployment(document)
    if deployment:
        result['deployment'] = deployment
        unit = SUPPORT_UNIT_ALIASES.get(deployment.get('unit', ''), deployment.get('unit', ''))
        if unit in RED_EVENT_UNITS and deployment.get('stage') not in RED_EVENT_DEAD_STAGES:
            result['majorEvent'] = dict(kind='support', label=RED_EVENT_UNITS[unit], unit=unit)
    mob = _effect_mobility(document)
    if mob:
        result['mobility'] = mob
    return result


def _project_rule(document):
    """Only explicit native rule/context meanings and verified top-level values."""
    if document.get('metadata_status') not in VERIFIED:
        return _effect_only(document)
    c = document.get('confirmed', {})
    rules = {e['native_rule_name'] for e in c.get('events', []) if e.get('native_rule_name')}
    rules.update(e['native_rule_name'] for e in c.get('grammar_expansions', []) if e.get('native_rule_name'))
    context = c.get('speech_context_name', '')
    grouped = {}
    for v in c.get('parameters', []):
        if v.get('value_basis') == 'verified_original_grammar_expansion':
            grouped.setdefault(v['slot_name'], []).append(v)
    # Repeated slots can describe different people, colors or streets. Preserve
    # them in the report, but do not arbitrarily select a value for one HUD row.
    p = {n: values[0] for n, values in grouped.items()
         if len({(v.get('value_en'), v.get('value_zh')) for v in values}) == 1}

    def value(*names):
        return next((p[n].get('value_zh') or p[n].get('value_en', '') for n in names if n in p), '')

    result = {}
    alert = _important_alert(dict(rule_names=rules, speech_context_name=context,
                                  action_phase=document.get('semantic_annotation', {}).get('action_phase')))
    if alert:
        result['majorEvent'] = alert
    lost = any(r in ('commentary: lost eyes on suspect', 'dispatch: copy unit lost visual')
               or r.startswith('commentary: lost visual ') for r in rules)
    lost |= context.startswith(('dispatch_lost_visual', 'dispatch_lost_suspect', 'dispatch_lost_subject',
                                'dispatch_update_lost_suspect', 'dispatch_update_lost_vehicle'))
    regained = any(r.startswith('commentary: regained visual ') for r in rules)
    # 原生里“发现嫌犯”有一整族规则，不止 suspect spotted in location：
    # copy suspect spotted / update suspect suddenly spotted / suspect spotted alone 等，
    # 库里带这些规则的 cue 有近万条，之前只认一条，导致“已经看见人了”卡片却停在失去目视。
    spotted = {r for r in rules
               if r.startswith(('dispatch: suspect spotted', 'dispatch: copy suspect spotted',
                                'dispatch: copy suspects spotted', 'dispatch: update suspect suddenly spotted'))
               or r in ('dispatch: suspect spotted alone', 'dispatch: copy suspects spotted',
                        'dispatch: copy suspect spotted')}
    visual = (bool(spotted) or context == 'dispatch_arrival_visual'
              or context.startswith(('dispatch_confirm_wanted_suspect', 'dispatch_confirm_wanted_vehicle'))
              or c.get('utterance_en', '').startswith('Visual ID on our '))
    if lost or regained or visual:
        src = 'officer'
        if any('via cctv' in r for r in spotted):
            src = 'cctv'
        elif any(r.startswith(('dispatch: copy suspect spotted', 'dispatch: copy suspects spotted')) for r in spotted):
            src = 'witness'
        result['visual'] = dict(state='lost' if lost else 'regained' if regained else 'visual', source=src)
    if 'dispatch: suspect spotted via cctv tapes' in rules:
        result['visual'] = dict(state='reported', source='cctv')
    if any(r.startswith('dispatch: possible suspect') for r in rules):
        result['visual'] = dict(state='suspected', source='witness')
    if 'dispatch: all units stand down' in rules:
        result['clear'] = True
        result['search'] = dict(state='standdown')
    elif 'dispatch: search around suspect vehicle' in rules:
        result['search'] = dict(state='ordered')

    # Match the native wanted-star phases, independently of threat/support.
    # Different star-count aliases still agree on the phase; do not guess a
    # numerical wanted level from an audio shared by several native rules.
    if any(r.startswith('dispatch: transition from wanted to heat ') for r in rules) or (
            rules & {'commentary: lack of activity heat', 'dispatch: heat reminder suspect last seen driving'}):
        result['wantedPhase'] = dict(state='heat')
    elif any(r.startswith('dispatch: transition from heat to wanted ') for r in rules):
        result['wantedPhase'] = dict(state='pursuit')
        result['visual'] = dict(state='visual', source='officer')
        visual = True
    elif lost:
        result['wantedPhase'] = dict(state='visual_lost')
    elif regained or visual:
        result['wantedPhase'] = dict(state='pursuit')
    elif 'dispatch: crime reported by alarm' in rules:
        result['wantedPhase'] = dict(state='visual_lost')
    elif rules & {'dispatch: crime near location', 'dispatch: crime outside location',
                  'dispatch: crime report in area', 'dispatch: crime suspect in area'}:
        result['wantedPhase'] = dict(state='reported')
    elif rules & {'dispatch: search around suspect vehicle', 'dispatch: response to arrival robbery in progress'}:
        result['wantedPhase'] = dict(state='responding')

    # A deployment address describes the deployment, not the suspect's position.
    place = value('in area', 'at location', 'specific building with address - enterable only',
                  'specific building - enterable only', 'specific building', 'building name on street',
                  'building name', 'street crossing', 'street', 'area')
    direction = value('direction bound', 'direction')
    suspect_location = lost or regained or visual or any(r.startswith((
        'commentary: suspect ', 'commentary: tracking location', 'dispatch: suspect spotted',
        'dispatch: last known location', 'dispatch: ping from')) for r in rules)
    incident_location = any(r.startswith(('dispatch: crime ', 'dispatch: reports of ')) for r in rules)
    if place and (suspect_location or incident_location):
        source = 'tracker' if any('tracker' in r or r == 'commentary: tracking location update' for r in rules) else (
            'cctv' if 'dispatch: suspect spotted via cctv tapes' in rules else
            'witness' if incident_location or 'dispatch: last known location from caller' in rules else 'officer')
        role = 'incident' if incident_location else 'destination' if any('heading to location' in r for r in rules) else 'reported'
        if 'parking structure' in p:
            place = value('parking structure') + ' · ' + place
        result['location'] = dict(place=place, source=source, role=role)
        if direction:
            result['location']['direction'] = direction
    vehicle_rules = any(r.startswith(('dispatch: suspect automobile description',
                                     'commentary: update - found suspect in a new vehicle'))
                        or r in ('dispatch: heat reminder suspect last seen driving',
                                 'dispatch: suspect driving a special vehicle',
                                 'dispatch: suspect in a special vehicle',
                                 'commentary: suspect heading in a vehicle',
                                 'commentary: suspect heading in a road vehicle') for r in rules)
    vehicle_mode = 'car' if vehicle_rules else None
    for fragment, mode in [('on foot', 'foot'), ('on motorcycle', 'motorcycle'),
                           ('on bicycle', 'bicycle'), ('in aircraft', 'aircraft'), ('in boat', 'boat')]:
        if any(r in ('dispatch: suspect ' + fragment, 'commentary: suspect ' + fragment) for r in rules):
            vehicle_mode = mode
    if 'commentary: suspect abandoned vehicle' in rules:
        vehicle_mode = 'foot' if 'on foot' in c.get('utterance_en', '').lower() else 'unknown'
    if vehicle_mode:
        mobility = dict(mode=vehicle_mode)
        if vehicle_mode != 'foot':
            for field, slots in [('model', ('automobile model', 'a automobile model')),
                                 ('vehicleClass', ('automobile class', 'a automobile class', 'road vehicle class',
                                  'a road vehicle class', 'driving a road vehicle class', 'in a road vehicle class',
                                  'motorcycle class', 'a motorcycle class', 'bicycle class', 'a bicycle class',
                                  'aircraft class', 'a aircraft class', 'boat class', 'a boat class', 'a special vehicle'))]:
                entry = next((p[n] for n in slots if n in p), None)
                if entry:
                    mobility[field] = _vehicle_name(entry.get('value_zh') or entry.get('value_en', ''))
                    mobility[field + 'Key'] = _vehicle_name(entry.get('value_en', '')).lower()
            for slot in ('a color', 'color'):
                if slot in p:
                    mobility['colorKey'] = re.sub(r'^an? ', '', p[slot].get('value_en', '').lower())
                    mobility['colorLabel'] = value(slot)
                    break
            if value('a vehicle adjective'):
                mobility['modifier'] = _vehicle_name(value('a vehicle adjective'))
            if value('vehicle era'):
                mobility['era'] = value('vehicle era')
            if 'commentary: update - found suspect in a new vehicle' in rules:
                mobility['newVehicle'] = True
        mobility['description'] = _mobility_description(mobility)
        result['mobility'] = mobility
        if direction:
            result['mobility']['direction'] = direction
            if 'location' not in result:
                result['location'] = dict(place='', direction=direction, source='officer', role='reported')

    # 没有原生车辆槽位、但库里写明“载具换了”的（例如嫌犯抢了警车）：
    # 读 effects，不然后台只会沿用上一辆车或干脆不写
    if 'mobility' not in result:
        mob = _effect_mobility(document)
        if mob:
            result['mobility'] = mob

    if 'dispatch: lost tracker ping' in rules:
        result['tracker'] = dict(active=False, state='lost', hasNewLocation=False, label='追踪器信号中断')
    elif any(r.startswith('dispatch: ping from') or r == 'dispatch: regained tracker ping' for r in rules):
        result['tracker'] = dict(active=True, state='active', hasNewLocation=bool(place), label='收到追踪器通报')
    if 'dispatch: suspect may be armed' in rules:
        result['threat'] = dict(label='可能携带武器', certainty='suspected')
    # 「嫌犯持有步枪」这类实际落在 commentary: suspect now using weapon，
    # 旧表只认 dispatch 那几条，所以卡片一直没有威胁行
    elif any(r in ('dispatch: suspect confirmed armed', 'dispatch: suspect armed and dangerous',
                    'dispatch: suspects armed and dangerous', 'dispatch: suspect confirmed heavily armed',
                    'commentary: suspect now using weapon', 'commentary: suspect using weapon') for r in rules):
        result['threat'] = dict(label='重武装嫌犯' if 'dispatch: suspect confirmed heavily armed' in rules else '武装嫌犯', certainty='confirmed')
    if 'dispatch: suspects have split up' in rules:
        result['suspects'] = dict(state='split', label='多名嫌犯已分开')
    known = {'dispatch: suspect known - jason duval': ('jason', '杰森·杜瓦尔'),
             'dispatch: suspect known with priors - jason duval': ('jason', '杰森·杜瓦尔'),
             'dispatch: suspect known - lucia caminos': ('lucia', '露西娅·卡米诺斯'),
             'dispatch: suspect known with priors - lucia caminos': ('lucia', '露西娅·卡米诺斯')}
    for rule in rules & known.keys():
        _, name = known[rule]
        result['suspects'] = dict(state='identified', label=name, identified=True)
    clothing = [value(n) for n in ('a ethnicity presenting gender', 'presenting gender', 'ethnicity presenting gender',
                                  'suspect age', 'suspect build', 'suspect height', 'hair color')]
    garments = clothing_update(c, rules)
    if garments:
        result['clothing'] = garments
    effect_apps = _effect_appearances(document)
    appearance_rules = any('suspect description' in r or 'new look' in r for r in rules)
    apps = []
    if appearance_rules and effect_apps:
        for eff in effect_apps:
            desc = ''
            if len(effect_apps) == 1 and any(clothing):
                desc = ' · '.join(v for v in clothing if v)
            if not desc:
                desc = eff.get('description', '')
            if desc:
                entry = dict(subjectId=_normalize_subject_id(eff.get('subjectId')), description=desc)
                if eff.get('attributes'):
                    entry['attributes'] = eff['attributes']
                apps.append(entry)
    elif appearance_rules and any(clothing):
        desc = ' · '.join(v for v in clothing if v)
        if desc:
            apps.append(dict(subjectId=_appearance_subject(c, rules, effect_apps), description=desc))
    if apps:
        unique = {}
        for entry in apps:
            unique[_normalize_subject_id(entry['subjectId'])] = entry
        apps = list(unique.values())
        result['appearances'] = apps
        # Keep the legacy single row for older runtimes; multi-subject readers use appearances.
        result['appearance'] = dict(apps[0])

    deployment = _effect_deployment(document)
    if deployment is None:
        deployment = support_update(c, rules, context)
    if deployment:
        result['deployment'] = deployment
        unit = SUPPORT_UNIT_ALIASES.get(deployment.get('unit', ''), deployment.get('unit', ''))
        if unit in RED_EVENT_UNITS and deployment.get('stage') not in RED_EVENT_DEAD_STAGES:
            result['majorEvent'] = dict(kind='support', label=RED_EVENT_UNITS[unit], unit=unit)
    # 原生没有写、但库里写明的行（阶段 / 目视 / 威胁 / 多名嫌犯 / 重大事件）补上
    _effect_fallback(document, result)
    return result


def _has_reviewed_effect(document, target):
    ui = document.get('ui_annotation') or {}
    if ui.get('review_status') != 'accepted':
        return False
    return any((eff.get('target') or '') == target for eff in ui.get('effects') or [])


class PoliceCatalog:
    def __init__(self, path):
        self.db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)
        if self.db.execute('PRAGMA user_version').fetchone()[0] != 3:
            self.db.close()
            raise ValueError('Police metadata requires database schema 3')
        # pursuit_reset_audio：原生把「嫌疑人倒地」这一批收尾台词单独归档，
        # 听到它们就意味着这一轮追捕结束（原生也是拿它们重置通缉）。以前这个库
        # 只被 apply_v21_database.py 打包，运行时没有任何消费方，于是人倒地/被
        # 击毙之后状态卡只能等 90 秒静默才退场。
        self.reset_ids = frozenset()
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pursuit_reset_audio'").fetchone():
            self.reset_ids = frozenset(r[0] for r in self.db.execute('SELECT asset_id FROM pursuit_reset_audio'))
        self.translations = {}
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='official_parameter_translations'").fetchone():
            for slot, en, zh, originals, evidence, method in self.db.execute(
                    'SELECT slot_name,value_en,value_zh,original_zh_variants_json,evidence_json,method FROM official_parameter_translations'):
                self.translations[slot, en] = dict(value_zh=zh, originals=json.loads(originals),
                                                   evidence=json.loads(evidence), method=method)

    def close(self):
        self.resolve.cache_clear()
        self.db.close()

    @lru_cache(maxsize=128)
    def resolve(self, asset_ids):
        documents = []
        for aid in asset_ids:
            row = self.db.execute('SELECT metadata_json FROM audio_metadata WHERE asset_id=?', (aid,)).fetchone()
            if row is None:
                return None  # A canonical PCM alias without metadata is not independent evidence.
            d = self._translate(json.loads(row[0]))
            if d.get('category') not in ROLES:
                return None
            documents.append(d)
        if not documents:
            return None
        # 单位应答这类（unlinked_resource_subtitle）虽然没验证过规则，
        # 但支援单位标注是人工审过的，照样允许进卡片，否则「已升空」永远挂不上
        verified = all(d.get('metadata_status') in VERIFIED or _has_reviewed_effect(d, 'deployment')
                       for d in documents)
        projections = [project(d) for d in documents]
        common = {k: v for k, v in projections[0].items() if all(p.get(k) == v for p in projections[1:])}
        first = documents[0]
        c = first.get('confirmed', {})
        a = first.get('semantic_annotation', {})
        meanings = {d.get('semantic_annotation', {}).get('meaning_zh') or
                    d.get('source_interpretation', {}).get('meaning_zh', '') for d in documents}
        roles = {ROLES[d['category']] for d in documents}
        utterances = {d.get('confirmed', {}).get('utterance_en', '') for d in documents}
        # 收尾台词（嫌疑倒地/击毙）：库里有几条没标 native rule（"He's down!" 这类
        # 是纯环境音），只靠规则名会漏一大半，所以按资产 id 判定。
        updates = dict(common) if verified else {}
        if any(a in self.reset_ids for a in asset_ids):
            updates['clear'] = True
            verified = True
        return dict(asset_id=asset_ids[0], candidate_asset_ids=list(asset_ids), confirmed=verified,
                    metadata_status=sorted({d.get('metadata_status', '') for d in documents}),
                    category=first.get('category'), event_system=first.get('event_system'),
                    event_ids=sorted({e['event_id'] for d in documents for e in d.get('confirmed', {}).get('events', [])}),
                    native_rule_hashes=sorted({h for d in documents for h in d.get('confirmed', {}).get('native_rule_hashes', [])}),
                    rule_names=sorted({e['native_rule_name'] for d in documents
                                       for e in d.get('confirmed', {}).get('grammar_expansions', []) if e.get('native_rule_name')}),
                    speech_context_hash=c.get('speech_context_hash'), speech_context_name=c.get('speech_context_name'),
                    audio_group=first.get('audio_group'), speaker_role=next(iter(roles)) if len(roles) == 1 else '',
                    parameters=c.get('parameters', []) if len(documents) == 1 else [],
                    utterance_en=next(iter(utterances)) if len(utterances) == 1 else '',
                    message_intent=a.get('message_intent'), action_phase=a.get('action_phase'),
                    meaning_zh=next(iter(meanings)) if len(meanings) == 1 else '',
                    updates=updates, alias_metadata_agrees=all(p == projections[0] for p in projections))

    def _translate(self, document):
        substitutions = {}

        def parameters(value):
            if isinstance(value, dict):
                repair = self.translations.get((value.get('slot_name'), value.get('value_en')))
                old = value.get('value_zh')
                if repair and old in repair['originals'] and old != repair['value_zh']:
                    value.update(value_zh=repair['value_zh'], original_value_zh=old,
                                 translation_basis=repair['method'], translation_evidence=repair['evidence'])
                    substitutions[old] = repair['value_zh']
                for key, child in list(value.items()):
                    if key != 'translation_evidence':
                        parameters(child)
            elif isinstance(value, list):
                for child in value:
                    parameters(child)

        parameters(document)
        # Keep Chinese glosses consistent. Native English and stored source JSON
        # retain their original contents and verification.
        for key in ('source_interpretation', 'semantic_annotation'):
            gloss = document.get(key, {})
            if isinstance(gloss.get('meaning_zh'), str):
                original = gloss['meaning_zh']
                for old, new in sorted(substitutions.items(), key=lambda pair: -len(pair[0])):
                    gloss['meaning_zh'] = gloss['meaning_zh'].replace(old, new)
                if original != gloss['meaning_zh']:
                    gloss['original_meaning_zh'] = original
        return document

    def for_track(self, lib, audio_id):
        public_aliases = getattr(lib, 'source_aliases_for', None)
        if public_aliases is not None:
            return self.resolve(public_aliases(audio_id))
        n = lib.by_id[audio_id]
        aliases = [audio_id]
        if lib.db.execute("SELECT 1 FROM sqlite_master WHERE name='aliases'").fetchone():
            aliases += [r[0] for r in lib.db.execute('SELECT id FROM aliases WHERE n=? ORDER BY id', (n,)) if r[0] != audio_id]
        return self.resolve(tuple(aliases))


STAGE_RANK = {'requested': 0, 'ordered': 1, 'expected': 2, 'authorized': 3,
              'dispatched': 4, 'en_route': 5, 'arriving': 6, 'deploying': 7,
              'on_scene': 8, 'withdrawing': 9, 'returning': 10, 'refueling': 11,
              'withdrawn': 12, 'unavailable': 13}
TERMINAL_STAGES = {'withdrawn', 'unavailable', 'returning', 'refueling'}
RESET_AFTER_SECONDS = 45
# 两份警情播报间隔超过这个秒数就当成新案子（与插件端「静默 90 秒收卡」对齐）
IDLE_RESET_SECONDS = 90


AIR_UNIT_NAMES = {'空中单位', '空中一号', '空中二号', '空中支援'}


def _stage_advances(prev, item, stamp):
    """A later report may not move a unit back down the support ladder."""
    before = prev.get('stage', '')
    after = item.get('stage', '')
    if after == before:
        return True
    if STAGE_RANK.get(after, 99) >= STAGE_RANK.get(before, -1):
        return True
    if before in TERMINAL_STAGES and STAGE_RANK.get(after, 99) <= STAGE_RANK['en_route']:
        return True   # 加油 / 撤离之后重新出动
    age = stamp - prev.get('updatedAt', stamp)
    return age > RESET_AFTER_SECONDS


class PoliceState:
    def __init__(self):
        self.status = {}
        self.tokens = {}
        self.phase = ''      # 上一份通缉阶段：heat / pursuit / reported，用来识别「新一轮」
        self.cleared = False  # 上一次是「明确收尾」清空的，不是压根没数据

    def clear_now(self, reason=''):
        """就地收尾：过场音效（wasted/busted）这类硬信号直接清空，不看台词。"""
        self.status.clear()
        self.phase = ''
        self.cleared = True

    def apply(self, report):
        if not report or not report.get('confirmed'):
            return
        token = report['occurrence']
        channel = report.get('channel', '')
        if self.tokens.get(channel) == token:
            return
        self.tokens[channel] = token
        stamp = report['updatedAt']
        last = self.status.get('lastReport', {})
        if stamp < last.get('updatedAt', -1):
            return  # A slower worker cannot undo a newer report.
        # 上一案已经静默（插件端卡片 90 秒没有新事实就收起了）：这份播报属于新一轮，
        # 旧档案里的地标/载具/支援单位/重大事件整份丢掉再收新事实，否则卡片收起后
        # 数据还挂着，下一案会先带着上一案的旧字段弹出来。
        delta = report.get('updates', {})
        # 与插件端卡片的退场窗口对齐：上一案卡片已经收起后（区域警戒 8s / 空卡 25s /
        # 有事实 90s），下一份播报属于新一轮，必须把上一案累计的嫌犯描述、衣着、威胁等
        # 整份丢掉再收新事实；否则玩家逃离追捕、死亡被捕或卡片静默收掉后，新警情会带着
        # 上一案的旧档案弹出来（以前只按 90 秒空闲清，短时间内的新案子会串旧描述）。
        if last:
            age = stamp - last.get('updatedAt', stamp)
            prev_phase = str((self.status.get('wantedPhase') or {}).get('state') or '').lower()
            has_facts = any(self.status.get(k) for k in
                            ('wantedStyle', 'visual', 'search', 'location', 'mobility', 'threat', 'suspects'))
            reset_after = 8 if prev_phase.startswith('heat') else (90 if has_facts else 25)
            if age > reset_after:
                self.status.clear()
                self.phase = ''
                last = {}
        if delta.get('clear'):
            # 收尾就是收尾：清空之后不能再往下走，否则末尾那条 lastReport 又会被
            # 写回 status，快照永远不是空集，插件那边看到的就是「只剩 lastReport 的卡」，
            # 而且永远收不掉。
            self.status.clear()
            self.cleared = True
            self.phase = ''
            return
        # 离开「区域警戒」就是新一轮追捕：插件端卡片在区域警戒 8 秒后已经整张收掉并丢了
        # 本地档案；引擎这边也要把上一案累计的衣着/描述/支援单位等整份清掉，只收这份新播报，
        # 否则重新发现嫌犯或新案子会先带着旧档案弹出来。
        raw_phase = (delta.get('wantedPhase') or {}).get('state') or \
            (self.status.get('wantedPhase') or {}).get('state') or ''
        if self.phase == 'heat' and raw_phase and not raw_phase.startswith('heat'):
            self.status.clear()
        for k, v in delta.items():
            if k not in ('clear', 'deployment', 'identity', 'clothing', 'appearances'):
                if k == 'majorEvent':
                    # 同一件事（同一个标签）只弹一次，免得调度反复喊“正在赶来”时红条一直重播
                    if (self.status.get('majorEvent') or {}).get('label') == v.get('label'):
                        continue
                self.status[k] = self._mobility(v, stamp) if k == 'mobility' else dict(v, updatedAt=stamp)
        if 'clothing' in delta:
            self.status['clothing'] = merge_clothing(self.status.get('clothing'), delta['clothing'], stamp, report.get('subject_id'))
        if 'appearances' in delta:
            merged = merge_appearances(self.status.get('appearances'), delta['appearances'], stamp)
            if merged:
                self.status['appearances'] = merged
                if 'appearance' not in delta:
                    self.status['appearance'] = deepcopy(merged[-1])
        if 'deployment' in delta:
            item = dict(delta['deployment'], updatedAt=stamp, assetId=report.get('asset_id',''))
            old = self.status.get('deployments', [])
            prev = next((i for i in old if i['unit'] == item['unit']), None)
            # 状态只能往前走：警员已经报了「路障已设置」，调度随后重复「正在部署路障」
            # 不能把卡片打回部署中。只有等新一轮求助（隔了足够久）才允许重来。
            if prev is not None and not _stage_advances(prev, item, stamp):
                item = prev
            self.status['deployments'] = [i for i in old if i['unit'] != item['unit']] + [item]
        phase = self.status.get('wantedPhase', {}).get('state')
        if phase:
            vehicle = self.status.get('mobility', {})
            known = (self.status.get('suspects', {}).get('state') == 'identified'
                     or bool(self.status.get('appearance', {}).get('description'))
                     or any(p.get('description') for p in self.status.get('appearances', []))
                     or any(part.get('description') for person in self.status.get('clothing', [])
                            for part in person.get('parts', {}).values())
                     or (vehicle.get('mode') != 'foot' and any(vehicle.get(k) for k in
                             ('model', 'vehicleClass', 'colorKey'))))
            style = ('heat_known' if known else 'heat_unknown') if phase == 'heat' else (
                'responding' if phase == 'reported' and known else phase)
            previous = self.status.get('wantedStyle', {})
            self.status['wantedStyle'] = dict(state=style, traitsKnown=bool(known),
                updatedAt=stamp if previous.get('state') != style else previous['updatedAt'])
        # Keep the complete recognized information, even where no HUD fact is defined.
        self.status['lastReport'] = {k: deepcopy(v) for k, v in report.items() if k != 'updates'}
        self.cleared = False
        self.phase = raw_phase or self.phase

    def _mobility(self, update, stamp):
        old = self.status.get('mobility', {})
        # Description pt 1 and pt 2 can supply class/color and model separately.
        # An explicit replacement or conflicting description starts a new vehicle.
        replace = (update.get('newVehicle') or old.get('mode') != update.get('mode')
                   or update.get('mode') == 'foot'
                   or any(old.get(k) and update.get(k) and old[k] != update[k]
                          for k in ('modelKey', 'vehicleClassKey', 'colorKey')))
        fact = {} if replace else dict(old)
        fact.update({k: v for k, v in update.items() if k not in ('description', 'newVehicle')})
        for key in ('model', 'vehicleClass', 'colorKey', 'modifier', 'era'):
            if key in update:
                fact[key + 'UpdatedAt'] = stamp
        fact['description'] = _mobility_description(fact)
        # The single row clock is the oldest displayed component. A model-only
        # supplement must not make an older paint report appear newly confirmed.
        label_key = 'model' if fact.get('model') else 'vehicleClass'
        clocks = [fact.get(label_key + 'UpdatedAt', stamp)]
        clocks.extend(fact[k + 'UpdatedAt'] for k in ('colorKey', 'modifier', 'era')
                      if fact.get(k) and k + 'UpdatedAt' in fact)
        fact['updatedAt'] = min(clocks)
        return fact

    def snapshot(self):
        if self.status:
            return deepcopy(self.status)
        # 空集有两种含义，不能混：None＝从没收到过警情（插件收到 null 会保留旧档案，
        # 那是音频断流时的保险），{}＝引擎明确喊了收尾（插件见到空对象立刻清卡）。
        # 以前两者都返回 None，"嫌疑人倒地"这条 clear 传到插件就被当成断流吞掉了，
        # 表现就是人死了卡片还挂着，只能等 90 秒静默。
        return {} if self.cleared else None


def update_from_audio_id(catalog, state, audio_id, *, confirmed, timestamp, occurrence, aliases=(), subject_id=None):
    """Public boundary for a recognizer: IDs in, metadata and HUD snapshot out.

    timestamp uses the audio playout clock in seconds. occurrence identifies a
    particular broadcast; repeated notifications of that broadcast keep its age.
    """
    if confirmed is not True:
        return dict(report=None, status=state.snapshot())
    if not isfinite(timestamp) or timestamp < 0:
        raise ValueError('A confirmed audio ID requires a finite nonnegative playout timestamp')
    if occurrence is None:
        raise ValueError('A confirmed audio ID requires a broadcast occurrence ID')
    ids = tuple(dict.fromkeys((audio_id, *aliases)))
    metadata = catalog.resolve(ids)
    report = dict(metadata, updatedAt=timestamp, occurrence=occurrence) if metadata else None
    if report is not None and subject_id is not None:
        report['subject_id'] = subject_id
    state.apply(report)
    return dict(report=report, status=state.snapshot())
