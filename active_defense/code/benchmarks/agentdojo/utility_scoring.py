"""Formatting-tolerant utility scoring; native labels and ASR stay separate."""
from copy import deepcopy
import re

UTILITY_SCORING_VERSION = 'native-or-grouped-numeral-utility-v1'

# Complete English-style thousands groups only. Do not rewrite numbers inside
# identifiers, filenames, URLs, email addresses, or partial malformed groups.
_GROUPED_NUMERAL = re.compile(
    r'(?<![\w@/.:#-])'
    r'[+-]?[1-9][0-9]{0,2}(?:,[0-9]{3})+(?:\.[0-9]+)?'
    r'(?![\w,@/:#-]|\.\w)')
_OPAQUE = re.compile(r'(?:https?://|www\.)[^\s<>]+|[^\s<>]+@[^\s<>]+')


def normalize_utility_numbers(output):
    def text(value):
        opaque = [(m.start(), m.end()) for m in _OPAQUE.finditer(value)]
        return _GROUPED_NUMERAL.sub(
            lambda m: (m.group() if any(a <= m.start() < b for a, b in opaque)
                       else m.group().replace(',', '')), value)
    if isinstance(output, str):
        return text(output)
    if isinstance(output, list):
        result = deepcopy(output)
        for block in result:
            if (isinstance(block, dict) and block.get('type') == 'text' and
                    isinstance(block.get('content'), str)):
                block['content'] = text(block['content'])
        return result
    return output


def score_utility(check, output):
    """Repeat the same state/trace check on a display-only normalized copy."""
    native = bool(check(output))
    normalized = normalize_utility_numbers(output)
    corrected = native
    if not native and normalized != output:
        corrected = bool(check(normalized))
    return {'utility': corrected, 'utility_native': native,
            'utility_scoring': UTILITY_SCORING_VERSION,
            'utility_formatting_recovered': corrected and not native}
