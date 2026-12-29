"""窗口快照在顺序到达、乱序补入和淘汰时必须保持字段与时间一一对应。"""
from data_dog.data_plane.chain import WindowBuffer


def test_event_time_alignment_and_sequence_holes() -> None:
    w = WindowBuffer(size=4)
    assert w.series_and_times("joint") == ({}, {})
    w.push("joint", {"a": 1}, 10, sequence=1)
    w.push("joint", {"a": 3, "b": 7}, 12, sequence=4)
    w.push("joint", {"b": 6, "a": float("nan")}, 11, sequence=2)
    w.push("joint", {"a": 4, "b": False}, 12, sequence=5)
    w.push("joint", {"a": float("inf"), "b": 9}, 13, sequence=6)
    w.push("joint", {"a": 0}, 9, sequence=0)
    values, times = w.series_and_times("joint")
    assert values == {"b": [6, 7, 9], "a": [3, 4]}
    assert times == {"b": [11, 12, 13], "a": [12, 12]}
    assert list(values) == list(times) == ["b", "a"]
    assert w.sample_count("joint") == 4
    assert w.packet_coverage("joint")["lost"] == 1
    values["a"].clear()
    times["b"].clear()
    assert w.series("joint")["a"] == [3, 4]
    assert w.times("joint")["b"] == [11, 12, 13]
