"""Source glyph screening, not a proof of orthography or handwriting quality."""
import hashlib
import numpy as np

SCRIPT_PAIRS = dict(zip('时测电为频图对长间组摄习节', '時測電為頻圖對長間組攝習節'))


def outline_fingerprint(contours):
    if not contours:
        return None
    points = np.concatenate(contours).astype(float)
    points -= points.min(0)
    extent = float(np.ptp(points, axis=0).max())
    if extent <= 0:
        return None
    normalized = np.round(points/extent, 8)
    normalized[normalized == 0] = 0  # canonicalize signed zero
    lengths = np.array([len(p) for p in contours], dtype=np.int64)
    return hashlib.sha256(lengths.tobytes()+normalized.tobytes()).hexdigest()


def script_pair_audit(ink, pairs=None):
    records = []
    for simplified, traditional in (SCRIPT_PAIRS if pairs is None else pairs).items():
        a, b = ink.raw(simplified), ink.raw(traditional)
        ah, bh = outline_fingerprint(a), outline_fingerprint(b)
        identical = ah is not None and ah == bh
        records.append({'simplified': simplified, 'traditional': traditional,
                        'simplified_present': ah is not None, 'traditional_present': bh is not None,
                        'identical_normalized_outline': identical, 'requires_visual_review': identical,
                        'simplified_fingerprint': ah, 'traditional_fingerprint': bh})
    return {'pairs': records, 'identical_pair_count': sum(r['requires_visual_review'] for r in records),
            'orthography_proven': False,
            'interpretation': 'Identical divergent-script pairs require visual review; different outlines do not prove correct simplified forms or common authorship.'}
