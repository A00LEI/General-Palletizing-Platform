import hashlib
import json


class MaterialCatalog:
    def __init__(self, payload):
        if not isinstance(payload, dict) or payload.get('version') != 1:
            raise ValueError('Invalid material catalog version')
        self.materials = payload.get('materials')
        if not isinstance(self.materials, dict) or not self.materials:
            raise ValueError('Material catalog is empty')
        self.by_barcode = {}
        for sku, codes in self.materials.items():
            if not isinstance(sku, str) or not sku.strip() or not isinstance(codes, list) or not codes:
                raise ValueError('Each SKU requires explicit barcode strings')
            for code in codes:
                if not isinstance(code, str) or not code or '\0' in code or '\r' in code or '\n' in code:
                    raise ValueError('Invalid barcode; preserve leading zeros as text')
                if len(code.encode('utf8')) > 128:
                    raise ValueError('Barcode exceeds supported byte capacity')
                if code in self.by_barcode:
                    raise ValueError('Duplicate barcode, including cross-SKU aliases')
                self.by_barcode[code] = sku
        self.fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def validate_skus(self, skus):
        missing = set(skus) - set(self.materials)
        if missing:
            raise ValueError('Missing SKU barcode mapping: {}'.format(sorted(missing)))

    def match(self, expected_sku, barcode):
        return bool(barcode) and self.by_barcode.get(barcode) == expected_sku
