"""Recognize which iPhone layout a composed canvas belongs to."""
from mash_cv.core.config import ScreenConfig
from mash_cv.core.templates import TemplateLoadError, TemplateStore
from mash_cv.detection.elements import _find_element, _find_named_target
from mash_cv.detection.screen import _detect_screen


def layout_matcher(settings: ScreenConfig, store: TemplateStore):
    def match(canvas, condition: dict) -> float:
        try:
            if screens := condition.get("screens"):
                result = _detect_screen(settings, store, canvas, screens)
                return result["score"] if result["screen"] != "Unknown" else 0.0
            spec = condition
            if "element" in condition:
                screen = settings.config.get("screens", {}).get(condition["screen"], {})
                spec = _find_named_target(screen, condition["element"])
            if not spec or not spec.get("template"):
                return 0.0
            result = _find_element(store, canvas, spec["template"], spec["region"], spec["threshold"],
                                   template_reference_width=spec.get("templateReferenceWidth"))
            return float(result.get("score", 0.0)) if result.get("found") else 0.0
        except TemplateLoadError:
            # Servers ship different templates. A missing one cannot select a layout.
            return 0.0

    return match
