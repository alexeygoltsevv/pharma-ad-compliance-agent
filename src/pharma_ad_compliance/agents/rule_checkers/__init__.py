from . import (
    art5_comparisons,
    art18_1_erir,
    art24_other,
    art24_p1_minors,
    art24_p2_specific_cases,
    art24_p3_no_side_effects,
    art24_p4_doctor_recommendation,
    art24_p5_mandatory_disclaimer,
    art25_supplements,
    banner_geometry,
    ohlp_matcher,
)

ALL_CHECKERS = (
    art24_p1_minors.check,
    art24_p2_specific_cases.check,
    art24_p3_no_side_effects.check,
    art24_p4_doctor_recommendation.check,
    art24_p5_mandatory_disclaimer.check,
    art24_other.check,
    art5_comparisons.check,
    art25_supplements.check,
    art18_1_erir.check,
)

__all__ = ["ALL_CHECKERS", "banner_geometry", "ohlp_matcher"]
