"""Evidence Pack: one JSON record of an AI-assisted code change, for review and functional safety.

    from backend.evidence import load_pack, validate_pack
    errors = validate_pack(load_pack('pack.json'))   # [] when valid

Schema v0 is ``backend/evidence/schemas/evidence-pack-v0.json``, pinned by SHA-256.
See docs/evidence-pack.md for the fields and their proposed ISO 26262-8 work-product mapping.
"""
from .pack import (
                   CANONICALIZATION,
                   FORMAT,
                   RELEASED_SCHEMAS,
                   SCHEMA_PATH,
                   SCHEMA_SHA256,
                   SCHEMA_VERSION,
                   PackError,
                   canonical_bytes,
                   is_valid,
                   load_pack,
                   load_schema,
                   pack_digest,
                   parse_pack,
                   schema_sha256,
                   validate_pack,
                   with_digest,
)
from .validator import SUPPORTED_KEYWORDS, SchemaError, check_schema, validate

__all__ = ['CANONICALIZATION', 'FORMAT', 'RELEASED_SCHEMAS', 'SCHEMA_PATH', 'SCHEMA_SHA256', 'SCHEMA_VERSION',
           'SUPPORTED_KEYWORDS', 'PackError', 'SchemaError', 'canonical_bytes', 'check_schema', 'is_valid',
           'load_pack', 'load_schema', 'pack_digest', 'parse_pack', 'schema_sha256', 'validate', 'validate_pack',
           'with_digest']
