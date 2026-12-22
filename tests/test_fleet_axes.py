"""Avoid mixing the two Go2 knee naming conventions across samples."""
import pytest

from data_dog.service.fleet_axes import infer_convention, resolve_axis, tag_axes


def part(axis):
    return "joint_motor.front_left_" + axis


@pytest.mark.parametrize(("names", "expected"), [
    ({"hip", "knee", "calf"}, "legacy"),
    ({"hip", "thigh", "knee"}, "standard"),
    ({"knee"}, "unknown"),
    ({"calf", "thigh"}, "unknown"),
    ({"other"}, "unknown"),
])
def test_infer_convention(names, expected):
    assert infer_convention({part(n) for n in names}) == expected


def test_unknown_knee_is_not_interchangeable():
    assert resolve_axis(part("knee"), "legacy") == part("thigh")
    assert resolve_axis(part("calf"), "legacy") == part("knee")
    assert resolve_axis(part("knee"), "standard") == part("knee")
    assert resolve_axis(part("knee"), "unknown") == ""
    assert resolve_axis(part("hip"), "unknown") == part("hip")
    assert resolve_axis("joint_motor.invalid_hip", "standard") == ""


def test_contradictory_frame_rejected():
    from types import SimpleNamespace

    events = [SimpleNamespace(component_ref=part(axis), occurred_at="t",
                              operating_condition="walk", metrics={"_fleet_axes": 1})
              for axis in ("thigh", "knee")]
    with pytest.raises(ValueError, match="axis"):
        tag_axes(events)


def test_convention_never_leaks_between_legs_or_timestamps():
    from types import SimpleNamespace
    events = [SimpleNamespace(component_ref=p, occurred_at=t, metrics={}, operating_condition="walk")
              for p, t in [
        (part("knee"), "a"), (part("calf"), "a"), ("joint_motor.rear_right_knee", "a"),
        (part("knee"), "b"), (part("thigh"), "b"), (part("knee"), "c")]]
    tag_axes(events)
    assert [r.metrics["_fleet_axes"] for r in events] == [1, 1, 0, 2, 2, 0]
