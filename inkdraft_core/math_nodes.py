"""One explicit math AST boundary for coverage, templates and external callers."""
OPS = {
    'sub': 2,
    'sup': 2,
    'frac': 2,
    'sqrt': 1,
    'nroot': 2,
    'abs': 1,
    'bar': 1,
    'hat': 1,
    'vec': 1,
    'int': 3,
    'sum': 3,
    'prod': 3,
    'lim': 2,
    'matrix': 1,
    'cases': 1,
    'aligned': 1,
}
LARGE_SYMBOLS = {'int': '∫', 'sum': '∑', 'prod': '∏'}


def normalize_math(node, *, legacy_lists=False):
    """Canonical objects and horizontal lists; opt in to legacy [op,...] lists.

    Tuple operations are accepted for existing Python callers. None is valid
    only for the optional operands of int/sum/prod/lim.
    """
    def operation(op, args):
        if not isinstance(op, str) or op not in OPS:
            raise ValueError('Unknown or malformed math node')
        if not isinstance(args, (list, tuple)) or len(args) != OPS[op]:
            raise ValueError('Wrong math operation arity')
        if op == 'matrix':
            rows = args[0]
            if (not isinstance(rows, list) or not 1 <= len(rows) <= 8 or
                any(not isinstance(r, list) or not 1 <= len(r) <= 8 for r in rows) or
                len({len(r) for r in rows}) != 1):
                raise ValueError('Matrix requires a rectangular array of 1 to 8 rows/columns')
            if any(cell == '' for row in rows for cell in row):
                raise ValueError('Matrix cells must be explicit, nonempty math nodes')
            return (op, [[normalize_math(c, legacy_lists=legacy_lists) for c in r] for r in rows])
        if op == 'cases':
            rows = args[0]
            if (not isinstance(rows, list) or not 1 <= len(rows) <= 12 or
                any(not isinstance(r, list) or not 1 <= len(r) <= 2 for r in rows)):
                raise ValueError('Cases requires 1 to 12 rows of 1 to 2 columns')
            norm_rows = []
            for r in rows:
                if r[0] == '':
                    raise ValueError('Cases first column must be nonempty')
                norm_rows.append([
                    '' if c == '' else normalize_math(c, legacy_lists=legacy_lists)
                    for c in r
                ])
            return (op, norm_rows)
        if op == 'aligned':
            rows = args[0]
            if (not isinstance(rows, list) or not 1 <= len(rows) <= 12 or
                any(not isinstance(r, list) or not 1 <= len(r) <= 8 for r in rows)):
                raise ValueError('Aligned requires 1 to 12 rows of 1 to 8 columns')
            norm_rows = []
            for r in rows:
                if all(c == '' for c in r):
                    raise ValueError('Aligned row must have at least one nonempty cell')
                norm_rows.append([
                    '' if c == '' else normalize_math(c, legacy_lists=legacy_lists)
                    for c in r
                ])
            return (op, norm_rows)
        if op == 'lim':
            return (op, *(None if a is None else normalize_math(a, legacy_lists=legacy_lists) for a in args))
        return (op, *(None if a is None and op in LARGE_SYMBOLS else normalize_math(a, legacy_lists=legacy_lists) for a in args))
    if isinstance(node,str): return node
    if isinstance(node,dict):
        if set(node)!={'op','args'} or not isinstance(node['args'],list):
            raise ValueError('Unknown or malformed math node')
        return operation(node['op'],node['args'])
    if isinstance(node,tuple):
        if not node: raise ValueError('Unknown or malformed math node')
        return operation(node[0],node[1:])
    if isinstance(node,list):
        if legacy_lists and node and isinstance(node[0],str) and node[0] in OPS:
            return operation(node[0],node[1:])
        return [normalize_math(n,legacy_lists=legacy_lists) for n in node]
    raise ValueError('Math content must be strings, lists, or op/args nodes')

def math_strings(node):
    """Include implicit native operators, exclude operation names and empty limits."""
    def walk(n):
        if isinstance(n,str): yield n
        elif isinstance(n,list):
            for a in n: yield from walk(a)
        else:
            op, *args = n
            if op in LARGE_SYMBOLS:
                yield LARGE_SYMBOLS[op]
            elif op == 'lim':
                yield 'lim'
            if op == 'hat':
                yield '\u0302'
            for a in args:
                if a is not None:
                    yield from walk(a)
    yield from walk(normalize_math(node))

def layout_math(node,ink,size=12,seed=1,natural=1,preview=False,*,legacy_lists=False):
    """External entry: validate AST first and render with the common engine."""
    from .engine import math_box
    return math_box(normalize_math(node,legacy_lists=legacy_lists),ink,size,seed,natural,preview)
