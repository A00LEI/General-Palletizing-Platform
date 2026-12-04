"""Display names for the existing byte/word-order combinations (32-bit values)."""

DATA_FORMATS = {
    'ABCD': ('big', 'big'),
    'CDAB': ('big', 'little'),
    'BADC': ('little', 'big'),
    'DCBA': ('little', 'little'),
}


def format_name(mapping):
    orders=(mapping['byte_order'],mapping['word_order'])
    return next(name for name,value in DATA_FORMATS.items() if value==orders)


def apply_format(mapping,name):
    mapping['byte_order'],mapping['word_order']=DATA_FORMATS[name]
