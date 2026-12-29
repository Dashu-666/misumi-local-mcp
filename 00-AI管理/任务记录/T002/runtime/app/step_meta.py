"""Read the bounded AP214 subset of this verified vendor export, not arbitrary STEP."""
from decimal import Decimal
import re


class InvalidStep(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise InvalidStep(reason)


def read_step(raw):
    text = raw.decode('ascii')
    # Preserve quoted strings when stripping comments. Reject unparsed constructs.
    text = re.sub(r"'(?:''|[^'])*'|/\*.*?\*/", lambda m: '' if m[0].startswith('/') else m[0],
                  text, flags=re.DOTALL)
    records = re.findall(r"(?:[^;']|'(?:''|[^'])*')+;", text)
    check(''.join(records).strip() == text.strip(), 'STEP 文本不完整')
    rows = [r.strip() for r in records]
    check(rows[:2] == ['ISO-10303-21;', 'HEADER;'] and rows[5:7] == ['ENDSEC;', 'DATA;']
          and rows[-2:] == ['ENDSEC;', 'END-ISO-10303-21;'], 'STEP 分区标记错误')
    check(re.fullmatch(r"FILE_SCHEMA\s*\(\s*\(\s*'AUTOMOTIVE_DESIGN\s*\{\s*1\s+0\s+10303\s+214\s+3\s+1\s+1\s*\}'\s*\)\s*\)\s*;", rows[4])
          and re.match(r"FILE_DESCRIPTION\s*\(\s*\(\s*'AP214 STEP file'", rows[2])
          and rows[3].startswith("FILE_NAME("), '需要本导出器的 STEP AP214 头部')
    entities = {}
    for row in rows[7:-2]:
        key, sep, val = row.partition('=')
        key = key.strip()
        check(sep and re.fullmatch('#[0-9]+',key) and key not in entities, '实体编号不合法或重复')
        entities[key] = re.sub(r"'(?:''|[^'])*'|\s+",lambda m:m[0] if m[0][0]=="'" else '', val[:-1])
    check(entities, '空 STEP 数据段')
    for e in entities.values():
        check(all(ref in entities for ref in re.findall(r'#\d+', re.sub(r"'(?:''|[^'])*'", '',e))),
              '实体引用不完整')
        check(not any(k in e for k in ('EXTERNALLY_DEFINED','EXTERNAL_SOURCE','DOCUMENT_FILE')),
              '不接受外部依赖')
    vals = list(entities.values())
    contexts = [v for v in vals if 'GEOMETRIC_REPRESENTATION_CONTEXT(' in v]
    check(contexts, '缺少坐标上下文')
    for context in contexts:
        match = re.search(r'GLOBAL_UNIT_ASSIGNED_CONTEXT\(\((#\d+),#\d+,#\d+\)\)', context)
        check(match, '找不到长度单位')
        unit = entities[match[1]]
        conv = re.search(r"CONVERSION_BASED_UNIT\('MILLIMETRE',(#\d+)\)", unit)
        if conv:
            length = re.fullmatch(r'LENGTH_MEASURE_WITH_UNIT\(LENGTH_MEASURE\((1\.?0*)\),(#\d+)\)',
                                  entities[conv[1]])
            check(length and Decimal(length[1]) == 1 and 'LENGTH_UNIT()' in unit, '毫米换算不正确')
            unit = entities[length[2]]
        check(re.fullmatch(r'\(LENGTH_UNIT\(\)NAMED_UNIT\(\*\)SI_UNIT\(\.MILLI\.,\.METRE\.\)\)',unit),
              '长度单位不是已支持的毫米')
    # A product name in the header or a subordinate part is not the assembly ID.
    assemblies = [m[1] for v in vals if (m:=re.fullmatch(
        r"PRODUCT_RELATED_PRODUCT_CATEGORY\('assembly','',\((#\d+)\)\)",v))]
    check(len(assemblies)==1, '不能唯一确定总成')
    assembly = assemblies[0]
    product = re.fullmatch(r"PRODUCT\('([^']*)','([^']*)','',\(#\d+\)\)",entities[assembly])
    check(product, '总成标识缺失')
    # Cross-check the assembly-category node against the root of the occurrence graph.
    occurrences = [re.findall(r'#\d+',v) for v in vals if v.startswith('NEXT_ASSEMBLY_USAGE_OCCURRENCE(')]
    check(len(occurrences)==3 and all(len(k)==2 for k in occurrences)
          and len({k[0] for k in occurrences})==1, '装配实例关系错误')
    definition = entities[occurrences[0][0]]
    check(definition.startswith("PRODUCT_DEFINITION("), '总成定义不存在')
    refs = re.findall(r'#\d+',definition)
    check(len(refs)==2 and re.fullmatch(
        r"PRODUCT_DEFINITION_FORMATION_WITH_SPECIFIED_SOURCE\('','',"+assembly+r",\.NOT_KNOWN\.\)",
        entities[refs[0]]), '总成定义和装配关系不符')
    return {'format':'STEP AP214','unit':'mm','internal_model':product[1],'product_name':product[2],
            'assembly_ref':assembly}
