"""crash_logs 纯逻辑测试（无外部依赖）。

运行：python src/features/ui/test_crash_logs.py
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
  sys.path.insert(0, HERE)

import crash_logs as CL  # noqa: E402


def test_missing_and_empty_dir():
  with tempfile.TemporaryDirectory() as tmp:
    missing = os.path.join(tmp, "nope")
    assert CL.list_crash_logs(missing) == []
    assert CL.crash_log_count(missing) == 0
    assert "未找到错误日志目录" in CL.crash_log_summary(missing)
    assert "无错误日志" in CL.crash_log_summary(tmp)
    assert CL.crash_log_dialog_html(missing).startswith("<b>错误日志</b>")


def test_listing_order_and_summary():
  with tempfile.TemporaryDirectory() as tmp:
    old = os.path.join(tmp, "old.log")
    new = os.path.join(tmp, "new.log")
    sub = os.path.join(tmp, "subdir")
    with open(old, "w", encoding="utf-8") as f:
      f.write("old crash\n")
    with open(new, "w", encoding="utf-8") as f:
      f.write("first line\nsecond <tag> line\n\n" + "x" * 400)
    os.makedirs(sub)
    os.utime(old, (1000, 1000))
    os.utime(new, (2000, 2000))

    logs = CL.list_crash_logs(tmp)
    assert [name for name, _, _ in logs] == ["new.log", "old.log"]
    assert CL.crash_log_count(tmp) == 2
    summary = CL.crash_log_summary(tmp, limit=2)
    assert "错误日志 2 个" in summary
    assert "- new.log" in summary and "- old.log" in summary
    assert "first line" in summary and "second <tag> line" in summary
    html = CL.crash_log_dialog_html(tmp, limit=2)
    assert "&lt;tag&gt;" in html and "<tag>" not in html
    assert "new.log" in html


def test_limit_and_excerpt_cap():
  with tempfile.TemporaryDirectory() as tmp:
    for i in range(6):
      p = os.path.join(tmp, f"c{i}.log")
      with open(p, "w", encoding="utf-8") as f:
        f.write("\n".join(f"line {j}" for j in range(30)))
      os.utime(p, (1000 + i, 1000 + i))
    logs = CL.list_crash_logs(tmp, limit=2)
    assert len(logs) == 2 and logs[0][0] == "c5.log"
    summary = CL.crash_log_summary(tmp, limit=2)
    assert "line 11" in summary and "line 12" not in summary


def main():
  test_missing_and_empty_dir()
  test_listing_order_and_summary()
  test_limit_and_excerpt_cap()
  print("OK")


if __name__ == "__main__":
  main()
