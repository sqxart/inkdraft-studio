"""Collect every unsupported content glyph before attempting a final PDF.

This is a coverage check, not visual approval, linguistic conversion, or layout
validation. Never count math AST operation names as printed content.
"""


from .math_nodes import OPS, math_strings


def inspect_content(content, ink):
    blocks, missing_text, missing_math = [], set(), set()
    cache = {}
    for block_id, block in content['blocks'].items():
        math_mode = 'math' in block
        text = ''.join(math_strings(block['math'])) if math_mode else block['text']
        records = []
        for ch in sorted(set(text)-set(' \t\r\n')):
            key = math_mode, ch
            if key not in cache:
                if ink.profile.get('private_math_punctuation') and ch in ',，、;；':
                    from .math_punctuation import body_glyph
                    box=body_glyph(ink,ch,12,0,0,True,'math' if math_mode else 'text')
                else:
                    box = ink.run(ch, 12, 0, natural=0, preview=True, math_mode=math_mode)
                cache[key] = [r['source'] for r in box.records]
            sources = cache[key]
            missing = not sources or 'MISSING_PREVIEW' in sources
            records.append({'char': ch, 'codepoint': f'U+{ord(ch):04X}', 'sources': sources, 'missing': missing})
            if missing:
                (missing_math if math_mode else missing_text).add(ch)
        blocks.append({'id': block_id, 'kind': 'math' if math_mode else 'text', 'characters': records})
    return {'status': 'MISSING_GLYPHS' if missing_text or missing_math else 'COVERED_NOT_VISUALLY_APPROVED',
            'missing_text': ''.join(sorted(missing_text)), 'missing_math': ''.join(sorted(missing_math)),
            'missing_unique_count': len(missing_text | missing_math), 'blocks': blocks,
            'silent_fallback': False, 'text_conversion': False}
