import re
import unicodedata
from collections import Counter
from decimal import Decimal


_NUMBER_WORDS = dict(zip(
    'zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split(), map(str, range(20))))
_NUMBER_WORDS.update(dict(zip('twenty thirty forty fifty sixty seventy eighty ninety'.split(), map(str, range(20, 100, 10)))))
_ZH_NUMBERS = dict(zip('零一二三四五六七八九十两', ['0', '1', '2', '3', '4', '5', '6', '7', '8', '9', '10', '2']))
_UNITS = {
    # "time" is often a noun ("four time gap settings"), so only the plural
    # form is treated as the unit 次.
    'times': '次', '次': '次',
    'seconds': '秒', 'second': '秒', 'secs': '秒', 'sec': '秒', 's': '秒', '秒': '秒',
    'minutes': '分钟', 'minute': '分钟', 'min': '分钟', '分钟': '分钟',
    'hours': '小时', 'hour': '小时', 'h': '小时', '小时': '小时',
    'kilometers': '公里', 'kilometres': '公里', 'km': '公里', '公里': '公里', '千米': '公里',
    'meters': '米', 'metres': '米', 'm': '米', '米': '米',
    'doors': '门', 'door': '门', '门': '门', 'touch': '键', '键': '键', '%': '%',
    '°c': '摄氏度', 'celsius': '摄氏度', '摄氏度': '摄氏度',
    '°f': '华氏度', 'fahrenheit': '华氏度', '华氏度': '华氏度',
    'kg': '千克', 'kilograms': '千克', '公斤': '千克', '千克': '千克',
    'lbs': '磅', 'lb': '磅', 'pounds': '磅', '磅': '磅', 'kpa': '千帕', '千帕': '千帕', 'psi': 'psi',
    'km/h': '公里/小时', 'kilometers per hour': '公里/小时', '公里/小时': '公里/小时',
    # Localized unit symbols: the same physical unit must not be reported as a
    # difference merely because it is written in the target language.
    'кг': '千克', 'км/ч': '公里/小时', 'км': '公里', 'см': '厘米', 'мм': '毫米', 'м': '米',
    'л': '升', 'г': '克', 'ч': '小时', 'мин': '分钟', 'сек': '秒',
    'l': '升', 'g': '克',
    'كغ': '千克', 'كم/س': '公里/小时', 'كم': '公里', 'سم': '厘米', 'مم': '毫米', 'م': '米',
    'ل': '升', 'غ': '克',
    'm/s': '米/秒', 'meters per second': '米/秒', '米/秒': '米/秒',
    'mph': '英里/小时', 'miles per hour': '英里/小时',
    # Chinese counters carry no physical unit; they still make the number a
    # quantity (4 个挡位 / 4 颗摄像头), so consume them without a canonical unit.
    '个': '', '颗': '', '条': '', '种': '', '项': '', '位': '', '处': '',
    '级': '', '挡': '', '套': '', '组': '', '车': '',
}
_UNIT_PATTERN = '|'.join(re.escape(unit) + (r'(?![a-z])' if unit.isascii() and unit.isalpha() else '')
                         for unit in sorted(_UNITS, key=len, reverse=True))
_NUMBER_STOPWORDS = {
    'of', 'or', 'and', 'is', 'to', 'in', 'on', 'the', 'a', 'an', 'that', 'this', 'for', 'with',
    'from', 'by', 'as', 'at', 'if', 'it', 'its', 'are', 'be', 'was', 'were', 'has', 'have', 'had',
    'will', 'can', 'may', 'must', 'should', 'not', 'no', 'all', 'any', 'each', 'other',
}
# Circled list markers are structure. NFKC turns them into digits, so remove
# them before normalization.
_CIRCLED_MARKER = re.compile(r'[①-⑳❶-❿]')
# "360° / 360-degree / 360全景" is a product term, not a measurement to verify.
_PRODUCT_360 = re.compile(r'(?<!\d)360(?:\s*°|\s*度|\s*[- ]?\s*degrees?)(?!\d)|(?<!\d)360(?=\s*全景)')


def _chinese_number(match):
    total, current = 0, 0
    for char in re.sub(r'\s', '', match[0]):
        if char in '十百千':
            total += (current or 1) * {'十': 10, '百': 100, '千': 1000}[char]
            current = 0
        else:
            current = current * 10 + int(_ZH_NUMBERS[char])
    return str(total + current)


def _relation(before, after):
    """Map wording around a number to an inclusive comparison, if any.

    Chinese 以上/以下 and English "more than"/"less than" are used loosely in
    manuals; treating > and >= (or < and <=) as the same relation avoids
    flagging equivalent range wording.
    """
    compact = re.sub(r'\s', '', before).lower()
    for pattern, relation in (
            (r'(?:>=|≥|atleast|notlessthan|nolessthan|至少[^0-9]{0,12}|不少于|不低于|不小于|及以上|以上|ormore)$', '>='),
            (r'(?:<=|≤|atmost|notmorethan|nomorethan|最多[^0-9]{0,12}|不超过|不大于|及以下|以下|orless)$', '<='),
            (r'(?:>|morethan|over|above|exceed(?:s|ed|ing)?[a-z]{0,24}|greaterthan|higherthan|beyond|超过|大于|以外|之外)$', '>='),
            (r'(?:<|lessthan|lowerthan|under|below|小于|不足)$', '<=')):
        if re.search(pattern, compact):
            return relation
    compact_after = re.sub(r'\s', '', after).lower()
    if re.match(r'(?:及以上|以上|以外|之外|ormore)', compact_after):
        return '>='
    if re.match(r'(?:及以下|以下|orless)', compact_after):
        return '<='
    return ''


def quantities(text: str) -> Counter:
    """Recognize a bounded set of common quantities; uncertain cases remain review records."""
    value = _CIRCLED_MARKER.sub(' ', text)
    value = unicodedata.normalize('NFKC', value).lower().replace('\n', ' ')
    # A leading list/page number is layout, not document content.
    value = re.sub(r'^\s*\d{1,4}\s*(?:[、)]|\.(?!\d))\s*', '', value)
    value = re.sub(r'^\s*\d{1,4}\s*[|｜]\s*', '', value)
    value = re.sub(r'(?<=\d),(?=\d{3}(?:\D|$))', '', value)
    # Decimal comma ("1,5 m") is a decimal mark, not a thousands separator.
    value = re.sub(r'(?<=\d),(?=\d{1,2}(?!\d))', '.', value)
    # Thousands grouping with a space ("10 000") is one number.
    value = re.sub(r'(?<=\d)[ \u00a0](?=\d{3}(?!\d))', '', value)
    # A space between the sign and the number is layout, not a different value.
    value = re.sub(r'(?<![\w)])([+-])[ \t]+(?=\d)', r'\1', value)
    # A PDF line break may fall inside "45km/h"; rejoin compound units first.
    value = re.sub(r'(?<=\d)(km|m)\s*/\s*(h|s)\b', r'\1/\2', value)
    value = _PRODUCT_360.sub(' ', value)
    # Ranges written as A-B, A~B, between A and B, or A≤v≤B.
    value = re.sub(r'\bfrom\s+([+-]?\d+(?:\.\d+)?)\s+to\s+([+-]?\d+(?:\.\d+)?)', r'\1 to \2', value)
    value = re.sub(r'\bbetween\s+([+-]?\d+(?:\.\d+)?)\s+and\s+([+-]?\d+(?:\.\d+)?)', r'\1 to \2', value)
    value = re.sub(r'([+-]?\d+(?:\.\d+)?)\s*(?:≤|<|>=|>)\s*[^\s\d]{1,16}\s*(?:≤|<|>=|>)\s*([+-]?\d+(?:\.\d+)?)',
                   r'\1 to \2', value)
    value = re.sub(r'(?<=\d)\s*[-–—~～]\s*(?=\d)', ' to ', value)
    # 2 个或 2 个以上 == 2 or more.
    value = re.sub(r'(\d+)\s*个?\s*或\s*\1\s*个?\s*(?:以上|及以上)', r'\1以上', value)
    # "once" is also a conjunction ("once the vehicle starts"); only convert
    # the frequency sense.
    value = re.sub(r'\bonce\b(?=\s+(?:a|an|per|every|each|daily|monthly|weekly|yearly)\b)', '1 times', value)
    value = re.sub(r'\bonce\b(?=\s*(?:[.,;:!?)]|$))', '1 times', value)
    value = re.sub(r'\b(at least|at most|more than|less than)\s+once\b', r'\1 1 times', value)
    value = re.sub(r'\btwice\b', '2 times', value)
    value = value.replace('one time', '1 times').replace('two times', '2 times')

    def english_number(match):
        words = re.split(r'[\s-]+', match[0])
        return str(sum(int(_NUMBER_WORDS[word]) for word in words))
    word_pattern = '|'.join(_NUMBER_WORDS)
    number_word = (r'\b(?:' + word_pattern + r')'
                   r'(?:[\s-]+(?:one|two|three|four|five|six|seven|eight|nine))?')
    value = re.sub(number_word + r'(?=\s+or\s+(?:more|less|fewer)\b)', english_number, value)
    value = re.sub(number_word + r'(?=[\s-]+(?:' + _UNIT_PATTERN + r'))', english_number, value)
    value = re.sub(number_word + r'(?=\s+(?!' + '|'.join(_NUMBER_STOPWORDS) + r'\b)[a-z][a-z-]*)',
                   english_number, value)
    # 第一次/上一次 are ordinals, not counts.
    value = re.sub(r'(?<![第上下这那同另每前零一二三四五六七八九十百千万两\d])'
                   r'[零一二三四五六七八九十百千两]+\s*'
                   r'(?=次|秒|分钟|小时|公里|米|门|键|个|颗|条|种|项|位|处|级|挡|套|组|车)',
                   _chinese_number, value)
    result = Counter()
    for match in re.finditer(r'([+-]?\d+(?:\.\d+)?)(?:\s*-?\s*(' + _UNIT_PATTERN + r'))?', value):
        number, unit = match.group(1), match.group(2)
        before, after = value[max(0, match.start() - 32):match.start()], value[match.end():match.end() + 14]
        canonical_unit = _UNITS.get(unit, '')
        numeric_value = Decimal(number)
        if canonical_unit == '公里':
            numeric_value *= 1000
            canonical_unit = '米'
        number = format(numeric_value.normalize(), 'f')
        result[(number, canonical_unit, _relation(before, after))] += 1
    return result


def numeric_difference(source: str, target: str):
    original, translated = quantities(source), quantities(target)
    if original == translated:
        return None
    return {
        'type': '数字单位', 'severity': '待复核',
        'title': '数字、单位或范围差异（待复核）',
        'explanation': '可能存在数字新增、遗漏、数值、单位或范围变化，也可能属于尚未识别的表达，需要核对。',
        'source': source, 'machine': target, 'human': '',
    }


def numeric_layout_issues(pages: list) -> list[dict]:
    issues = []
    for page in pages:
        for index, block in enumerate(page['blocks']):
            difference = numeric_difference(block['source'], block['text'])
            if difference:
                review = block.get('numeric_review') or {}
                attempts = review.get('attempts', [])
                difference['retry_count'] = len(attempts)
                if review.get('status') == 'pending':
                    difference['title'] = '数字修正后仍需人工复核'
                    difference['explanation'] = (f"已尝试修正 {len(attempts)} 次，仍无法确认整段正确；保留初译。"
                                                 + review.get('reason', ''))
                    difference['original_machine'] = review.get('original', block['text'])
                    difference['last_candidate'] = attempts[-1].get('candidate', '') if attempts else ''
                else:
                    difference['explanation'] += '此历史段落尚未执行自动数字修正。'
                issues.append({'id': f"numeric-{page['page']}-{index}", 'page': page['page'], **difference})
    return issues


def visible_layout_issues(issues: list) -> list[dict]:
    """Hide obsolete equivalent-expression notices without rewriting saved PDFs."""
    visible = []
    for issue in issues:
        if '归一化一致' in (issue.get('title') or ''):
            continue
        if issue.get('type') in ('数字单位', '数字表达') or issue.get('id', '').startswith('numeric-'):
            difference = numeric_difference(issue.get('source', ''), issue.get('machine', ''))
            if difference is None:
                continue
            if not issue.get('retry_count'):
                issue = {**issue, **difference, 'retry_count': 0,
                         'explanation': difference['explanation'] + '此历史段落尚未执行自动数字修正。'}
        visible.append(issue)
    return visible


def normalize(text: str) -> str:
    # Keep case and punctuation: aggressive normalization can incorrectly reuse a TM entry.
    return " ".join(unicodedata.normalize("NFC", text).split())


def applies(term: str, source: str) -> bool:
    if re.fullmatch(r"[A-Za-z0-9 _-]+", term):
        return re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", source, re.I) is not None
    return term.casefold() in source.casefold()


def check(source: str, target: str, terms: list) -> list[str]:
    issues = []
    difference = numeric_difference(source, target)
    if difference:
        issues.append(difference['title'])
    pattern = r"\{\{[^{}]+\}\}|\{[A-Za-z_][\w.]*\}|%\([\w]+\)s|%s|</?[A-Za-z][^>]*>"
    if Counter(re.findall(pattern, source)) != Counter(re.findall(pattern, target)):
        issues.append("占位符或标记不一致")
    for term in terms:
        if applies(term["source"], source) and term["target"].casefold() not in target.casefold():
            issues.append(f"未使用指定术语：{term['source']} → {term['target']}")
        if term.get("forbidden") and term["forbidden"].casefold() in target.casefold():
            issues.append(f"出现禁用译法：{term['forbidden']}")
    if not target.strip():
        issues.append("译文不能为空")
    return issues
