"""Pure calendar rules. Callers supply the effective local day."""
import re
from copy import deepcopy
from datetime import date, timedelta

PRINTED = ('use-by', 'expiration', 'best-by', 'sell-by', 'printed', 'packed-on', 'harvested')
DATES = ('purchaseDate', 'addedDate', 'trackingStart', 'openedDate', 'cookedDate',
         'frozenDate', 'thawingDate', 'thawedDate', 'mealDate')
OPTIONS = {'storage': ('unknown', 'pantry', 'refrigerator', 'freezer'),
           'opened': ('unknown', 'yes', 'no'), 'wasFrozen': ('unknown', 'yes', 'no')}
FIELDS = {'name', 'quantity', 'category', 'brand', 'packageSize', 'notes', 'storageInstructions',
          'openedShelfLifeMin', 'openedShelfLifeMax', *OPTIONS, *DATES, *PRINTED}
ARCHIVE = ('Consumed', 'Discarded', 'Undo intake')


def valid(value):
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def shift(day, days):
    try:
        return (date.fromisoformat(day) + timedelta(days=days)).isoformat()
    except OverflowError:
        return day


def category(name):
    name = str(name).lower()
    if re.fullmatch(r'(organic |fresh |baby )*spinach', name):
        return 'fresh spinach'
    if re.fullmatch(r'(organic |fresh )*strawberr(y|ies)', name):
        return 'fresh strawberries'
    if re.search(r'\b(deli (turkey|ham|meat)|lunch meat)\b', name):
        return 'deli meat'
    return 'leftovers' if re.search(r'\bleftovers?\b', name) else 'other'


def normalize(raw):
    x = deepcopy(raw)
    x['storage'] = x.get('storage') or 'unknown'
    x['category'] = x.get('category') or category(x.get('name'))
    labels = x.setdefault('printedDates', {})
    info = x.setdefault('dateInfo', {})
    kind = x.get('dateType')
    if valid(x.get('date')):
        if kind in ('opened', 'cooked'):
            x.setdefault(kind + 'Date', x['date'])
        elif kind != 'estimated':
            labels.setdefault(kind if kind in PRINTED else 'printed', x['date'])
    for key in DATES + PRINTED:
        if valid((labels if key in PRINTED else x).get(key)):
            info.setdefault(key, dict(source='legacy', confidence='unknown'))
    return x


def evaluate(raw, day):
    x = normalize(raw)
    labels = x['printedDates']
    questions, reminders = [], []
    unanswered = set()

    def ask(key, text):
        unanswered.add(key)
        if key not in x.get('skipped', []):
            questions.append(dict(key=key, text=text, choices=x.get('conflicts', {}).get(key, [])))

    def remind(due, reason, kind='quality'):
        reminders.append(dict(date=due, reason=reason, kind=kind))

    freezer = x['storage'] == 'freezer'
    deli = x['category'] == 'deli meat'
    cooked = x['category'] == 'leftovers' or valid(x.get('cookedDate'))
    use, frozen = labels.get('use-by'), x.get('frozenDate')
    opened = x.get('openedDate')
    if x['storage'] not in OPTIONS['storage'][1:]:
        ask('storage', 'Where is this stored?')
        remind(day, 'Check storage and refrigeration requirements', 'check')
    if not valid(frozen) and (freezer or x.get('wasFrozen') == 'yes' or x.get('thawingDate')
                              or x.get('thawedDate') or (valid(use) and use < day and x.get('wasFrozen') != 'no')):
        ask('frozenDate', f'Was it frozen before {use}? Enter the date if known.' if valid(use)
            else 'When did you freeze it?')
        remind(day, 'Freezing history unclear. Check handling before use.', 'check')
    if cooked and not valid(x.get('cookedDate')):
        ask('cookedDate', 'When did you cook this?')
    limit = x.get('openedShelfLifeMin') or x.get('openedShelfLifeMax')
    if deli or limit or 'after opening' in str(x.get('storageInstructions')).lower():
        if not valid(opened):
            if x.get('opened') == 'yes':
                ask('openedDate', 'When was it opened?')
            elif x.get('opened') != 'no':
                ask('opened', 'Have you opened this?')
    for key in x.get('conflicts', {}):
        if key in PRINTED:
            ask(key, f'Which {key} date is correct? Check the label.')
    for key in PRINTED[:5]:
        value = labels.get(key)
        if valid(value) and not (freezer and valid(frozen) and frozen <= value):
            suffix = 'store rotation' if key == 'sell-by' else 'check label and storage'
            remind(shift(value, -1), f'{key.capitalize()} {value} · {suffix}')
    if x.get('dateType') == 'estimated' and valid(x.get('date')) and not freezer:
        remind(x['date'], 'Estimated quality check')
    x['estimatedFreshness'] = None
    if freezer and valid(frozen):
        if ((valid(use) and frozen > use)
                or (valid(x.get('cookedDate')) and shift(x['cookedDate'], 3) <= frozen)
                or (deli and valid(opened) and shift(opened, 3) <= frozen)):
            remind(day, 'Check handling before freezing. Freezing cannot undo unsafe storage.', 'check')
        remind(shift(frozen, 30), 'Review freezer rotation for quality')
        # Skipping a question hides the prompt, but supplies no handling evidence.
        if not unanswered and not any(r['kind'] == 'check' for r in reminders):
            due = shift(x['mealDate'], -1) if valid(x.get('mealDate')) else shift(frozen, 30)
            remind(due, 'Consider refrigerator thawing for a meal after checking storage history', 'thaw')
    elif x['storage'] == 'refrigerator':
        start = next((x[k] for k in ('purchaseDate', 'trackingStart') if valid(x.get(k))), None)
        window = {'fresh spinach': (3, 5), 'fresh strawberries': (0, 3)}.get(x['category'])
        if (start and window and not (frozen or x.get('thawingDate') or x.get('thawedDate'))
                and not any(valid(labels.get(k)) for k in PRINTED[:5])):
            lo, hi = window
            source = 'purchase' if start == x.get('purchaseDate') else 'tracking start'
            x['estimatedFreshness'] = {'from': shift(start, lo), 'to': shift(start, hi),
                                       'source': source, 'confidence': 'estimate'}
            remind(shift(start, lo or hi - 1), f'Estimated quality check · {lo}–{hi} days from {source}')
        if valid(x.get('thawedDate')):
            remind(x['thawedDate'], 'Review thawed food and time refrigerated before freezing', 'safety')
        elif x.get('thawingDate'):
            ask('thawedDate', 'Has it fully thawed? Enter the date when ready.')
        elif valid(frozen):
            ask('thawingDate', 'When did refrigerator thawing start?')
        if valid(x.get('cookedDate')):
            remind(shift(x['cookedDate'], 3), 'Check leftovers · 3–4 days continuously refrigerated', 'safety')
        if valid(opened) and x.get('opened') != 'no':
            if deli:
                remind(shift(opened, 3), 'Check opened deli meat · 3–5 days continuously refrigerated', 'safety')
            if re.fullmatch(r'[0-9]{1,4}', str(limit)) and 0 < int(limit) <= 3650:
                remind(shift(opened, int(limit)), 'Verify after-opening instructions on label')
    elif x['storage'] == 'pantry' and (deli or cooked or x.get('thawedDate')):
        remind(day, 'Check refrigeration requirements', 'check')
    if questions:
        remind(day, questions[0]['text'], 'check')
    active = x.get('lifecycleStatus') not in ARCHIVE
    if not active:
        reminders.clear()
        questions.clear()
    reminders.sort(key=lambda r: r['date'])
    snooze = x.get('snoozeUntil') if valid(x.get('snoozeUntil')) else ''
    # Keep urgent checks in the digest, but don't put uncertain history in Use soon.
    priority = ('check', 'safety', 'thaw') if 'frozenDate' in unanswered else ('safety', 'check', 'thaw')
    first = next((r for kind in priority for r in reminders
                  if r['kind'] == kind and r['date'] <= day), reminders[0] if reminders else None)
    x['reminderDate'] = max(first['date'], snooze) if first else None
    x['reminderReason'] = first['reason'] if first else None
    x['dateInfo']['reminderDate'] = dict(source='rule', confidence='estimate')
    group = None
    if active and snooze <= day:
        if first and first['date'] <= day:
            group = {'check': 'Needs clarification', 'thaw': 'Consider thawing'}.get(first['kind'], 'Use soon')
        elif valid(x.get('addedDate')) and x['addedDate'] >= shift(day, -6):
            group = 'Recently added'
    return dict(item=x, active=active, questions=questions, reminders=reminders, group=group)


def correct(changes, day):
    if not changes or changes.keys() - FIELDS:
        raise ValueError('Unknown or missing correction')
    patch = dict(changes)
    if patch.get('openedDate'):
        patch['opened'] = 'yes'
    if patch.get('opened') == 'no':
        patch['openedDate'] = None
    if patch.get('frozenDate'):
        patch['wasFrozen'] = 'yes'
    if patch.get('wasFrozen') == 'no':
        patch['frozenDate'] = None
    for key, value in patch.items():
        if key in OPTIONS and value not in OPTIONS[key]:
            raise ValueError('Invalid ' + key)
        if key in DATES + PRINTED:
            if value is not None and (not valid(value) or (key in DATES and key != 'mealDate' and value > day)):
                raise ValueError('Invalid date for ' + key)
        elif key in ('openedShelfLifeMin', 'openedShelfLifeMax', 'quantity'):
            if value is not None and (not re.fullmatch(r'[0-9]{1,7}', str(value)) or int(value) < 1):
                raise ValueError('Enter a positive count')
        elif value is not None and not isinstance(value, str):
            raise ValueError('Invalid text')
        if key in ('name', 'category') and not (value or '').strip():
            raise ValueError('Missing ' + key)
    return patch


def transition(raw, action, day, changes=None):
    x = normalize(raw)
    if x.get('lifecycleStatus') in ARCHIVE and action != 'Restore':
        raise ValueError('Restore this item first')
    if action == 'Restore' and x.get('lifecycleStatus') not in ARCHIVE:
        raise ValueError('Item is already active')
    if action == 'Opened today' and x.get('openedDate'):
        raise ValueError('Already opened. Correct the date instead.')
    if action == 'Freeze today' and x['storage'] == 'freezer' and x.get('frozenDate'):
        raise ValueError('Already frozen. Correct the date instead.')
    if action == 'Fully thawed' and x.get('thawedDate'):
        raise ValueError('Already thawed')
    if action == 'Start thawing' and (x.get('thawingDate') or x.get('thawedDate')):
        raise ValueError('Thawing already recorded')
    patches = {
        'Opened today': dict(opened='yes', openedDate=day),
        'Start thawing': dict(storage='refrigerator', thawingDate=day, thawedDate=None),
        'Fully thawed': dict(storage='refrigerator', thawedDate=day),
        'Move to refrigerator': dict(storage='refrigerator'),
        'Remind me later': dict(snoozeUntil=shift(day, 1)),
        'Restore': dict(lifecycleStatus='active'),
        **{k: dict(lifecycleStatus=k) for k in ARCHIVE},
    }
    if action in ('Freeze today', 'Already frozen'):
        frozen = x.get('frozenDate') if x['storage'] == 'freezer' else None
        patch = dict(storage='freezer', frozenDate=day if action == 'Freeze today' else frozen,
                     thawedDate=None, thawingDate=None, wasFrozen='yes')
    elif action == 'Corrected':
        patch = correct(changes, day)
    elif action == 'Skipped':
        patch = dict(skipped=list(dict.fromkeys([*x.get('skipped', []), *changes])))
    elif action in patches:
        patch = patches[action]
    else:
        raise ValueError('Unknown lifecycle action')
    patch.setdefault('snoozeUntil', None)
    before = {}
    for k, v in patch.items():
        target = x['printedDates'] if k in PRINTED else x
        before[k] = target.get(k)
        target[k] = v
        if k in DATES + PRINTED or k == 'snoozeUntil':
            x['dateInfo'][k] = dict(source='user', confidence='confirmed' if v else 'unknown')
        if k in PRINTED:
            x.get('conflicts', {}).pop(k, None)
            if x.get('dateType') == k or (not x.get('date') and k in PRINTED[:5]):
                x.update(date=v, dateType=k if v else 'unknown')
        if k in ('openedDate', 'cookedDate') and x.get('dateType') == k[:-4]:
            x['date'] = v
    if (valid(x.get('thawingDate')) and valid(x.get('thawedDate'))
            and x['thawingDate'] > x['thawedDate'] and {'thawingDate', 'thawedDate'} & patch.keys()):
        raise ValueError('Thawing cannot start after the fully thawed date')
    if action != 'Skipped':
        x['skipped'] = [k for k in x.get('skipped', []) if k not in patch]
    x.setdefault('history', []).append(dict(action=action, day=day, source='user', before=before, changes=patch))
    return evaluate(x, day)['item']
