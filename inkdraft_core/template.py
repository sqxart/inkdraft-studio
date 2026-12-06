"""Strict fixed-template overlay: immutable source, regions, content revision log."""
from pathlib import Path
import hashlib
import io
import json
import math
import numpy as np
import pymupdf
from reportlab.pdfgen import canvas
from .engine import FontInk, paragraph, math_box, draw_box, stable_seed
from .coverage import inspect_content
from .region_layout import region_alignment_option,solve_region_translation
from .pen_effects import effect_options,apply_pen_effects,points_hash
from .math_nodes import normalize_math


def file_sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _module_sha(path):
    """在源码或 PyInstaller 冻结态下返回渲染模块文件哈希。"""
    target = Path(path)
    if target.is_file():
        return file_sha(target)
    return hashlib.sha256(f"frozen:{target.name}".encode("utf-8")).hexdigest()


def _ink_bounds(box, preset):
    contours = [p for shape in box.shapes for p in shape.contours]
    points = np.concatenate(contours) if contours else np.zeros((1, 2))
    pen = max((max(s.stroke, s.outline_width) for s in box.shapes), default=0)*preset['pen_weight']/2
    return [float(points[:, 0].min()-pen), float(points[:, 1].min()-pen),
            float(points[:, 0].max()+pen), float(points[:, 1].max()+pen)]


class RegionFitError(ValueError):
    """Keep the strict-render error while exposing its actual measured layout."""

    def __init__(self, region_id, ink_bounds, lines):
        super().__init__('Content does not fit region; revise content/configuration without changing the template: '+region_id)
        self.ink_bounds = ink_bounds
        self.lines = lines


def _layout_coverage(content, ink):
    """Isolate malformed answers so later regions still receive diagnostics."""
    rows, invalid, missing_text, missing_math = [], {}, set(), set()
    for block_id, block in content['blocks'].items():
        try:
            if not isinstance(block, dict) or ('math' not in block and not isinstance(block.get('text'), str)):
                raise ValueError('Content block needs text or a structured math expression')
            checked = inspect_content({'blocks': {block_id: block}}, ink)
            rows.extend(checked['blocks'])
            missing_text.update(checked['missing_text'])
            missing_math.update(checked['missing_math'])
        except (ValueError, TypeError) as exc:
            invalid[block_id] = str(exc)
            rows.append({'id': block_id, 'status': 'INVALID_CONTENT', 'characters': [], 'error': str(exc)})
    status = ('INVALID_CONTENT' if invalid else
              'MISSING_GLYPHS' if missing_text or missing_math else 'COVERED_NOT_VISUALLY_APPROVED')
    return {'status': status, 'missing_text': ''.join(sorted(missing_text)),
            'missing_math': ''.join(sorted(missing_math)),
            'missing_unique_count': len(missing_text | missing_math), 'blocks': rows,
            'invalid_blocks': invalid, 'silent_fallback': False, 'text_conversion': False}, invalid


def decode_math(node):
    return normalize_math(node)


def writing_state(name, levels):
    """Resolve a finite UI choice using the bundle's own calibrated levels."""
    if name is None:
        return None
    if name not in ('none', 'default', 'looser') or name not in levels:
        raise ValueError('Unknown writing state: '+str(name))
    return _validated_state({'name': name, 'factor': levels[name]})


def _validated_state(state):
    if state is None:
        return {'name': 'region-default', 'factor': 1.0}
    if (not isinstance(state, dict) or set(state) != {'name', 'factor'}
            or state['name'] not in ('none', 'default', 'looser')
            or type(state['factor']) not in (int, float) or not math.isfinite(state['factor'])
            or not 0 <= state['factor'] <= 1.5):
        raise ValueError('Writing state requires a named finite factor within 0..1.5')
    if ((state['name'] == 'none' and state['factor'] != 0)
            or (state['name'] == 'default' and state['factor'] != 1)
            or (state['name'] == 'looser' and state['factor'] <= 1)):
        raise ValueError('Writing state factor contradicts none/default/looser semantics')
    return dict(state)


def _prepare_regions(original, config, content, ink, preset, seed, preview, state):
    alignment_mode=region_alignment_option(ink.profile)
    effects=effect_options(ink.profile)
    if set(content['blocks']) != {r['id'] for r in config['regions']}:
        raise ValueError('Content block ids must match configured regions exactly')
    staged, edits = [], []
    # Validate every block before saving any output. Draft previews may show
    # missing placeholders; final rendering always requires full glyph coverage.
    for region in config['regions']:
        configured_natural = region.get('naturalness', 1)
        if (type(configured_natural) not in (int, float) or not math.isfinite(configured_natural)
                or not 0 <= configured_natural <= 1.5):
            raise ValueError('Region naturalness must be finite within 0..1.5: '+region['id'])
        effective_natural = min(1.5, configured_natural*state['factor'])
        pg, rect = region['page']-1, pymupdf.Rect(region['rect'])
        if pg < 0 or pg >= len(original) or not original[pg].rect.contains(rect):
            raise ValueError('Region outside original page')
        for protected in config.get('protected_regions', []):
            if protected['page'] == pg+1 and rect.intersects(pymupdf.Rect(protected['rect'])):
                raise ValueError('Fill region intersects protected region: '+region['id'])
        block = content['blocks'][region['id']]
        if region.get('kind', 'text') == 'text':
            original_answer = block.get('original_text', block['text'])
            if original_answer != block['text']:
                if not block.get('edit_reason'):
                    raise ValueError('Shortened content needs an edit_reason')
                edits.append({'id': region['id'], 'before': original_answer, 'after': block['text'], 'reason': block['edit_reason']})
            box, lines = paragraph(block['text'], ink, region['size_pt'], rect.width,
                                   region['leading_pt'], stable_seed(seed, region['id']),
                                   natural=effective_natural, preview=preview)
            if ''.join(l['text'] for l in lines) != block['text']:
                raise ValueError('Layout altered content')
        else:
            box = math_box(decode_math(block['math']), ink, region['size_pt'], stable_seed(seed, region['id']),
                           natural=effective_natural, preview=preview)
            # Reserve actual stroke clearance, then centre vertically. A
            # maximum-pen bbox margin alone can otherwise falsely reject a
            # fine absolute-value bar at y=.2pt because another symbol is bold.
            box = box.shifted(.8, max(.8, (rect.height-box.height)/2))
            lines = None
        effects_metadata=None
        if effects is not None:
            box,effects_metadata=apply_pen_effects(box,seed,region['id'],region['size_pt'],
                region['leading_pt'] if region.get('kind','text')=='text' else 0,
                effects,effective_natural)
        alignment=None
        if alignment_mode:
            alignment=solve_region_translation(_ink_bounds(box,preset),rect.width,rect.height)
            if alignment['can_fit'] and any(alignment['shift_pt']):
                box=box.shifted(*alignment['shift_pt'])
        if effects_metadata is not None and not effects_metadata['identity']:
            for shape,record in zip((s for s in box.shapes if not s.stroke),box.records):
                record['pen_effects']=dict(record['pen_effects'],render_geometry_sha256=points_hash(shape.contours))
            effects_metadata['render_geometry_space']='region-local-after-alignment'
        bounds = _ink_bounds(box, preset)
        if bounds[0] < -.05 or bounds[1] < -.05 or bounds[2] > rect.width or bounds[3] > rect.height:
            error=RegionFitError(region['id'],bounds,lines)
            if alignment is not None:
                error.region_alignment=alignment
            if effects_metadata is not None:
                error.pen_effects=effects_metadata
            raise error
        metadata={'id': region['id'], 'page': pg+1, 'rect': list(rect),
                                      'kind': region.get('kind', 'text'), 'lines': lines,
                                      'configured_naturalness': configured_natural,
                                      'effective_naturalness': effective_natural,
                                      'content': block.get('math') if region.get('kind') == 'math' else block['text'],
                                      'glyph_records': box.records}
        if alignment is not None:
            metadata['region_alignment']=alignment
        if effects_metadata is not None:
            metadata['pen_effects']=effects_metadata
        staged.append((pg,rect,box,metadata))
    return staged, edits


def inspect_layout(source, config, content, ink, preset, seed=20261019, state=None):
    """Read-only all-region preflight using strict rendering's real preparation.

    A fit is only glyph coverage and region containment, not answer adequacy,
    collision detection, visual approval, or a generated/protected output PDF.
    """
    state = _validated_state(state)
    ids = [r['id'] for r in config['regions']]
    if len(ids) != len(set(ids)) or set(content['blocks']) != set(ids):
        raise ValueError('Unique content block ids must match configured regions exactly')
    source = Path(source).resolve()
    data = source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if config.get('source_sha256') and config['source_sha256'] != digest:
        raise ValueError('Template hash differs from the adapted template')
    coverage, invalid = _layout_coverage(content, ink)
    by_id = {row['id']: row for row in coverage['blocks']}
    results = []
    with pymupdf.open(stream=data, filetype='pdf') as original:
        if len(original) != config['page_count']:
            raise ValueError('Template page count mismatch')
        for region in config['regions']:
            block_id = region['id']
            record = {key: region[key] for key in ['id', 'page', 'rect', 'size_pt', 'leading_pt'] if key in region}
            missing = ''.join(c['char'] for c in by_id[block_id]['characters'] if c['missing'])
            if block_id in invalid:
                record.update(status='INVALID_CONTENT', error=invalid[block_id])
            elif missing:
                record.update(status='MISSING_GLYPHS', missing=missing)
            else:
                try:
                    kind = region.get('kind', 'text')
                    block = content['blocks'][block_id]
                    if kind not in ('text', 'math') or (kind == 'math') != ('math' in block):
                        raise ValueError('Content kind does not match region: '+block_id)
                    staged, _ = _prepare_regions(original, dict(config, regions=[region]),
                                                {'blocks': {block_id: block}}, ink, preset,
                                                seed, False, state)
                    _, _, box, prepared = staged[0]
                    record.update(status='FITS_NOT_VISUALLY_APPROVED', ink_bounds_pt=_ink_bounds(box, preset),
                                  configured_naturalness=prepared['configured_naturalness'],
                                  effective_naturalness=prepared['effective_naturalness'],
                                  lines=prepared['lines'])
                    if 'region_alignment' in prepared:
                        record['region_alignment']=prepared['region_alignment']
                    if 'pen_effects' in prepared:
                        record['pen_effects']=prepared['pen_effects']
                except RegionFitError as exc:
                    record.update(status='DOES_NOT_FIT', ink_bounds_pt=exc.ink_bounds,
                                  lines=exc.lines, error=str(exc))
                    if hasattr(exc,'region_alignment'):
                        record['region_alignment']=exc.region_alignment
                    if hasattr(exc,'pen_effects'):
                        record['pen_effects']=exc.pen_effects
                except ValueError as exc:
                    record.update(status='INVALID_LAYOUT', error=str(exc))
            results.append(record)
    if file_sha(source) != digest:
        raise ValueError('Source file changed during inspection')
    errors = sum(r['status'] != 'FITS_NOT_VISUALLY_APPROVED' for r in results)
    return {'status': 'LAYOUT_ERRORS' if errors else 'LAYOUT_FITS_NOT_VISUALLY_APPROVED',
            'source_sha256': digest, 'page_count': config['page_count'], 'style': ink.profile['id'],
            'seed': seed, 'pen_weight': preset['pen_weight'], 'writing_state': state,
            'layout_config_sha256': hashlib.sha256(json.dumps(config, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
            'coverage': coverage, 'regions': results, 'error_count': errors,
            'template_written': False, 'pdf_written': False, 'physical_print_verified': False,
            'visual_or_answer_adequacy_approved': False, 'cross_region_collisions_checked': False}


def render_template(source, config, content, ink, output, preset, seed=20261019, preview=False, state=None):
    state = _validated_state(state)
    source, output = Path(source).resolve(), Path(output).resolve()
    audit_output = output.with_suffix('.audit.json')
    pending = output.with_name(output.stem+'.pending.pdf')
    products = [output, audit_output, pending]
    if source in products or any(p.exists() for p in products):
        raise ValueError('Output PDF, audit and pending files must all be new and distinct from the original template')
    coverage = inspect_content(content, ink)
    if coverage['missing_unique_count'] and not preview:
        raise ValueError('Missing glyphs; no PDF written: text='+coverage['missing_text']+'; math='+coverage['missing_math'])
    digest = file_sha(source)
    if config.get('source_sha256') and config['source_sha256'] != digest:
        raise ValueError('Template hash differs from the adapted template')
    # Open from bytes, and close on every error path (important on Windows).
    with pymupdf.open(stream=source.read_bytes(), filetype='pdf') as original:
        if len(original) != config['page_count']:
            raise ValueError('Template page count mismatch')
        original_contents = [p.read_contents() for p in original]
        original_text = [p.get_text() for p in original]
        staged, edits = _prepare_regions(original, config, content, ink, preset, seed, preview, state)
        for pg, rect, box, _ in staged:
            stream = io.BytesIO()
            cv = canvas.Canvas(stream, pagesize=(rect.width, rect.height), invariant=1, pageCompression=1)
            draw_box(cv, box, 0, 0, rect.height, preset['ink'], preset['pen_weight'])
            cv.save()
            with pymupdf.open(stream=stream.getvalue(), filetype='pdf') as overlay:
                original[pg].show_pdf_page(rect, overlay, 0, overlay=True)
        output.parent.mkdir(parents=True, exist_ok=True)
        if pending.exists():
            raise ValueError('Prior pending artifact exists; inspect it before retrying')
        original.save(pending, garbage=0, deflate=True)
    checks = []
    with pymupdf.open(source) as src, pymupdf.open(pending) as result:
        for i in range(len(src)):
            if tuple(src[i].mediabox) != tuple(result[i].mediabox) or tuple(src[i].cropbox) != tuple(result[i].cropbox) or src[i].rotation != result[i].rotation:
                raise ValueError('Original page configuration changed')
            if result[i].get_text() != original_text[i]:
                raise ValueError('Original template text changed')
            # Save uses garbage=0, so original content-stream object numbers
            # remain stable. Check their decoded bytes, not just extracted text.
            for xref in src[i].get_contents():
                if src.xref_stream(xref) != result.xref_stream(xref):
                    raise ValueError('Original content-stream bytes changed')
            if not any(pg == i for pg, _, _, _ in staged) and result[i].read_contents() != original_contents[i]:
                raise ValueError('Untouched page content stream changed')
            a, b = src[i].get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False), result[i].get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
            aa = np.frombuffer(a.samples, np.uint8).reshape(a.height, a.width, a.n)
            bb = np.frombuffer(b.samples, np.uint8).reshape(b.height, b.width, b.n)
            allowed = np.zeros(aa.shape[:2], dtype=bool)
            for pg, rect, _, _ in staged:
                if pg == i:
                    x0, y0, x1, y1 = (int(v*2) for v in rect)
                    allowed[max(0, y0-2):y1+3, max(0, x0-2):x1+3] = True
            delta = np.max(np.abs(aa.astype(np.int16)-bb.astype(np.int16)), axis=2)
            outside = int(delta[~allowed].max()) if (~allowed).any() else 0
            if outside > 3:
                raise ValueError(('Unexpected ink outside fill regions', i+1, outside))
            checks.append({'page': i+1, 'template_text_unchanged': True, 'page_configuration_unchanged': True,
                           'original_content_streams_preserved': True,
                           'outside_region_max_delta': outside})
    if file_sha(source) != digest:
        raise ValueError('Source file changed during rendering')
    pending.rename(output)
    audit = {'source_sha256': digest, 'output_sha256': file_sha(output), 'page_count': len(checks),
             'preview': preview, 'style': ink.profile['id'], 'blocks': [r for _, _, _, r in staged],
             'coverage': coverage,
             'writing_state': dict(state, policy='multiply-region-value-cap-at-1.5'),
             'style_parameters': ink.profile,
             'style_parameters_sha256': hashlib.sha256(json.dumps(ink.profile, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
             'renderer_files': {name: _module_sha(Path(__file__).parent/name) for name in
                                ['engine.py', 'template.py', 'coverage.py', 'glyph_edits.py', 'native_math_defaults.json', 'region_layout.py', 'pen_effects.py', 'math_nodes.py', 'large_operators.py']},
             'layout_config_sha256': hashlib.sha256(json.dumps(config, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
             'content_edits': edits, 'template_checks': checks, 'physical_print_verified': False}
    with audit_output.open('x', encoding='utf-8') as audit_file:
        audit_file.write(json.dumps(audit, ensure_ascii=False, indent=2))
    return audit
