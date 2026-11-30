"""Fixed delivery failures with trusted, content-free diagnostic coordinates."""

from functools import wraps

from jsonschema import ValidationError as SchemaError
from pydantic import ValidationError as ModelError


_FIELDS = frozenset("""
claims evidence kind paragraph_id ref_id quote coverage paragraph_ids image_ref_ids
gaps kinds named_subjects id subject_ids text name article_id claim_ids claim_refs
stock_relations event_stock_relations negative_stock_decisions event_stock_negatives rejected_stock_roles
other_relations abstentions other_abstentions alternatives selected_article_id
subject_claims role_claims contradiction_claims claim_ref additional_evidence
counterclaim_assessments disposition reason relationship role subtype keypoints
target_ref gap_ref target_gap_assessments event_gap_assessments impact assessment
reason_code missing_evidence subject_claim_ids role_claim_ids contradiction_claim_ids
claim_id relations event_choice gap_assessments target event_id schema_version
source_version_sha256 start end blob_sha256 decoded_pixel_sha256 decoder_version
""".split())
_KINDS = frozenset({"paragraph", "image", "citation", "claim", "target", "gap", "coverage"})


def safe_location(path):
    result = []
    for part in path:
        if not (type(part) is int and part >= 0 or type(part) is str and part in _FIELDS):
            break
        result.append(part)
    return tuple(result)


class DeliveryError(ValueError):
    """Only call with a fixed code; neither paths nor kinds enter the message."""

    def __init__(self, code, *, diagnostic_location=(), diagnostic_reference_kind=None):
        super().__init__(code)
        self.diagnostic_location = safe_location(diagnostic_location)
        self.diagnostic_reference_kind = (
            diagnostic_reference_kind if diagnostic_reference_kind in _KINDS else None)


def validation_location(error):
    if isinstance(error, SchemaError):
        return safe_location(error.absolute_path)
    return safe_location(error.errors(include_url=False, include_context=False, include_input=False)[0]["loc"])


def boundary(error_type, *, invalid_code, schema_code):
    """Detach validation exceptions after leaving their exception handlers."""
    def decorate(function):
        @wraps(function)
        def guarded(*args, **kwargs):
            location, kind = (), None
            try:
                return function(*args, **kwargs)
            except DeliveryError as exc:
                code = str(exc)
                location, kind = exc.diagnostic_location, exc.diagnostic_reference_kind
            except (SchemaError, ModelError) as exc:
                code, location = schema_code, validation_location(exc)
            except (ValueError, TypeError, KeyError, IndexError, AttributeError,
                    StopIteration, OverflowError, RecursionError):
                code = invalid_code
            raise error_type(code, diagnostic_location=location, diagnostic_reference_kind=kind) from None
        return guarded
    return decorate
