"""820px @2x Retina 问题摘要诊断长图生成器（完全对齐 YES-BD2 problem_image.py）。

始终采用亮色（淡紫）高可读色板渲染，不受客户端深/浅色模式影响：
包含任务名称、结束状态、版本与运行时间、窗口/环境信息、最近执行步骤 `steps`、
关键识别读数 `reads`、折叠日志、5 帧前序行为胶片条 `before` 以及最终定格画面。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import time
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QStandardPaths, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QImage,
    QPainter,
    QPen,
)

from yes_nk.config import RESOURCE_ROOT
from yes_nk.gui import quest_theme, theme
from yes_nk.tasks import problem_report

ICON_FILE = RESOURCE_ROOT / "assets" / "icon.png"
SUPPORTED = ((1920, 1080), (1600, 900), (1280, 720), (2560, 1440), (3840, 2160))

WIDTH = 820
PAD = 22
CARD_PAD = 16
SCALE = 2

HOW_TEXT = {"stop": "手动停止", "error": "程序出错", "fail": "失败"}

READ_TEXT_ITEMS = 4
READ_TEXT_CHARS = 200
STRIP_GAP = 8


def _c(token: str) -> QColor:
    """诊断长图固定取用亮色语义令牌，避免深浅色下截图风格不统一。"""
    return QColor(theme.LIGHT[token])


def t(text: str) -> str:
    return text


def tf(template: str, **values: Any) -> str:
    return template.format(**values)


def _env_of(record: dict[str, Any]) -> dict[str, Any]:
    problem = record.get("problem") or {}
    return dict(problem.get("env") or record.get("env") or {})


def _reads_of(record: dict[str, Any]) -> list[dict[str, Any]]:
    return list((record.get("problem") or {}).get("reads") or [])


def _steps_of(record: dict[str, Any]) -> list[dict[str, Any]]:
    return list((record.get("problem") or {}).get("steps") or [])


def _logs_of(record: dict[str, Any]) -> list[dict[str, Any]]:
    problem = record.get("problem") or {}
    return list(problem.get("logs") or record.get("logs") or [])


def _local(ts: float) -> datetime:
    return datetime.fromtimestamp(ts).astimezone()


def _size_supported(size: Any) -> bool:
    if not isinstance(size, (list, tuple)) or len(size) < 2:
        return False
    return any(abs(int(size[0]) - w) <= 2 and abs(int(size[1]) - h) <= 2 for w, h in SUPPORTED)


def ended_text(record: dict[str, Any]) -> str:
    return t(problem_report.ENDED_TEXT.get(str(record.get("ended") or ""), "跑完了"))


def where_text(record: dict[str, Any]) -> str:
    problem = record.get("problem") or {}
    if not problem:
        return t("没有失败，也没有中途停下")
    reason = (
        problem.get("stage")
        or problem.get("note")
        or t(HOW_TEXT.get(str(problem.get("how") or ""), ""))
    )
    parts = [t(str(problem.get("task") or "")), t(str(reason))]
    note = str(problem.get("note") or "")
    stage = str(problem.get("stage") or "")
    if stage and note and note not in stage:
        parts.append(t(note))
    return " · ".join(part for part in parts if part)


def size_text(env: dict[str, Any]) -> str:
    size = env.get("game_size")
    if not size:
        return ""
    mode = t(str(env.get("window_mode") or ""))
    return f"{size[0]}×{size[1]} {mode}".strip()


def screen_parts(env: dict[str, Any]) -> list[str]:
    parts = [size_text(env)] if env.get("game_size") else []
    if env.get("scaling"):
        parts.append(tf("缩放 {n}%", n=env["scaling"]))
    if "hdr" in env:
        parts.append(t("HDR 开") if env["hdr"] else t("HDR 关"))
    if env.get("capture_method"):
        parts.append(str(env["capture_method"]))
    if "clone" in env:
        parts.append(t("用了桌面分身") if env["clone"] else t("没用分身"))
    return [p for p in parts if p]


def last_line(record: dict[str, Any]) -> str:
    logs = _logs_of(record)
    stage = str((record.get("problem") or {}).get("stage") or "").strip().rstrip("。.")
    if stage:
        logs = [entry for entry in logs if stage not in str(entry.get("text") or "")]
    if not logs:
        return ""
    worst = [entry for entry in logs if int(entry.get("level") or 0) >= 30]
    entry = (worst or logs)[-1]
    text = str(entry.get("text") or "")
    if int(entry.get("count") or 1) > 1:
        text = tf("{text}，重复 {n} 次", text=text, n=entry["count"])
    return text


def read_line(record: dict[str, Any]) -> str:
    reads = _reads_of(record)[-READ_TEXT_ITEMS:]
    text = "；".join(f"{entry.get('key')}={entry.get('text')}" for entry in reads)
    return text[:READ_TEXT_CHARS]


def version_text(env: dict[str, Any]) -> str:
    version = str(env.get("version") or "").strip().lstrip("vV")
    return f"v{version}" if version else ""


def summary_text(record: dict[str, Any]) -> str:
    """生成剪贴板纯文本诊断摘要。"""
    env = _env_of(record)
    head = f"【YES-NK {version_text(env)}】".replace(" 】", "】")
    lines = [f"{head}{t(str(record.get('label') or ''))} · {ended_text(record)}"]
    where = where_text(record)
    lines.append(tf("停在：{where}", where=where) if record.get("problem") else where)
    parts = screen_parts(env)
    if parts:
        lines.append(tf("画面：{parts}", parts=" · ".join(parts)))
    last = last_line(record)
    if last:
        lines.append(tf("最后：{text}", text=last))
    read = read_line(record)
    if read:
        lines.append(tf("读到：{text}", text=read))
    return "\n".join(lines)


def file_name(record: dict[str, Any]) -> str:
    moment = _local(float(record.get("finished") or time.time()))
    return f"YES-NK-{t('问题')}-{moment:%m-%d-%H%M}.png"


def full_log_name(record: dict[str, Any]) -> str:
    moment = _local(float(record.get("finished") or time.time()))
    return f"YES-NK-{t('完整记录')}-{moment:%m-%d-%H%M}.txt"


class _Pen:
    """自上而下测量并绘制诊断长图（首遍测量总高度，次遍绘制到 @2x QImage）。"""

    def __init__(self, painter: QPainter | None, family: list[str]) -> None:
        self.p = painter
        self.family = family

    def say(self, text: str) -> str:
        return text

    def font(self, size: float, bold: bool = False, mono: bool = False) -> QFont:
        f = QFont()
        f.setFamilies(self.family)
        if mono:
            f.setStyleHint(QFont.StyleHint.Monospace)
        f.setPixelSize(round(size))
        f.setWeight(QFont.Weight.Normal)
        if bold:
            theme.strong(f)
        return f

    def text_height(self, text: str, f: QFont, width: float) -> float:
        metrics = QFontMetricsF(f)
        rect = metrics.boundingRect(
            QRectF(0, 0, width, 100000), Qt.TextFlag.TextWordWrap, self.say(text)
        )
        return max(metrics.height(), rect.height())

    def text(
        self,
        x: float,
        y: float,
        width: float,
        text: str,
        f: QFont,
        colour: QColor,
        align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft,
    ) -> float:
        shown = self.say(text)
        height = self.text_height(shown, f, width)
        if self.p is not None:
            self.p.setFont(f)
            self.p.setPen(colour)
            self.p.drawText(
                QRectF(x, y, width, height),
                int(align) | int(Qt.TextFlag.TextWordWrap),
                shown,
            )
        return height

    def round_rect(self, rect: QRectF, colour: QColor, r: float) -> None:
        if self.p is not None:
            self.p.setPen(Qt.PenStyle.NoPen)
            self.p.setBrush(colour)
            self.p.drawRoundedRect(rect, r, r)


def _paint(
    pen: _Pen,
    record: dict[str, Any],
    frame: QImage | None,
    before: list[tuple[Any, QImage]] = (),  # type: ignore[assignment]
) -> float:
    ink = _c("ink")
    ink2 = _c("ink2")
    ink3 = _c("ink3")
    accent = _c("primary")
    bad_col = _c("badge_must_ink")
    bad_soft = _c("bad_soft")
    ok_col = _c("ok")
    ok_soft = _c("ok_soft")
    warn_col = _c("warn")

    env = _env_of(record)
    inner = WIDTH - 2 * PAD
    y = float(PAD)

    # 顶部品牌标识 + 版本 + 时间 + 结束状态胶囊
    if pen.p is not None:
        logo = QImage(str(ICON_FILE)) if ICON_FILE.exists() else QImage()
        if not logo.isNull():
            pen.p.drawImage(QRectF(PAD, y, 40, 40), logo)
        else:
            pen.round_rect(QRectF(PAD, y, 40, 40), accent, 11)
    title_x = PAD + 52
    pen.text(title_x, y, 420, t("YES-NK 问题摘要"), pen.font(20, True), ink)
    finished = float(record.get("finished") or time.time())
    sub = " · ".join(
        p for p in (version_text(env), f"{_local(finished):%Y-%m-%d %H:%M}") if p
    )
    pen.text(title_x, y + 26, 420, sub, pen.font(13), ink3)
    state = ended_text(record)
    bad = record.get("ended") != problem_report.DONE
    state_font = pen.font(15)
    state_width = QFontMetricsF(state_font).horizontalAdvance(state) + 28
    state_rect = QRectF(WIDTH - PAD - state_width, y + 5, state_width, 30)
    pen.round_rect(state_rect, bad_soft if bad else ok_soft, 15)
    if pen.p is not None:
        pen.p.setFont(state_font)
        pen.p.setPen(bad_col if bad else ok_col)
        pen.p.drawText(state_rect, Qt.AlignmentFlag.AlignCenter, state)
    y += 54

    # 基本事实卡片
    rows: list[tuple[str, str, QColor | None]] = []
    counts = record.get("counts")
    run = t(str(record.get("label") or "日常运行"))
    if counts:
        run += (
            "（"
            + tf(
                "完成 {done} · 跳过 {skip} · 失败 {fail}",
                done=counts.get("done", 0),
                skip=counts.get("skip", 0),
                fail=counts.get("fail", 0),
            )
            + "）"
        )
    rows.append((t("这次跑的"), run, None))
    rows.append(
        (
            t("停在") if record.get("problem") else t("结果"),
            where_text(record),
            bad_col if record.get("problem") else None,
        )
    )
    extras = record.get("extra_problems") or []
    if extras:
        extra_names = "、".join(
            str(ep.get("task") or "-") for ep in extras[:4] if isinstance(ep, dict)
        )
        if len(extras) > 4:
            extra_names += f" 等 {len(extras)} 项"
        rows.append((t("其余失败"), extra_names, warn_col))
    size = env.get("game_size")
    if size:
        shown = size_text(env)
        if not _size_supported(size):
            shown += "  " + t("（请改成：1920×1080、1600×900 或 1280×720）")
        rows.append((t("游戏画面"), shown, None if _size_supported(size) else warn_col))
    screen: list[str] = []
    if env.get("client_size"):
        cs = env["client_size"]
        screen.append(f"客户区 {cs[0]}×{cs[1]}")
    if env.get("scaling"):
        screen.append(tf("缩放 {n}%", n=env["scaling"]))
    if env.get("capture_method"):
        screen.append(f"抓图：{env['capture_method']}")
    if screen:
        rows.append((t("环境详情"), " · ".join(screen), None))
    other: list[str] = []
    if "clone" in env:
        other.append(t("用了桌面分身") if env["clone"] else t("没用分身"))
    if other:
        rows.append((t("运行方式"), " · ".join(other), None))
    y = _card(pen, y, inner, lambda p, top: _rows(p, top, inner, rows))

    steps = _steps_of(record)
    if steps:
        y = _card(pen, y, inner, lambda p, top: _steps(p, top, inner, steps))

    reads = _reads_of(record)
    if reads:
        y = _card(pen, y, inner, lambda p, top: _reads(p, top, inner, reads))

    logs = _logs_of(record)
    if logs:
        title = t("停下前的记录") if record.get("problem") else t("最后的记录")
        y = _card(pen, y, inner, lambda p, top: _logs(p, top, inner, title, logs))

    shots = [(at, image) for at, image in before if image is not None and not image.isNull()]
    if shots:
        at = float((record.get("problem") or {}).get("at") or record.get("finished") or 0)
        y = _card(pen, y, inner, lambda p, top: _strip(p, top, inner, shots, at))

    if frame is not None and not frame.isNull():

        def picture(p: _Pen, top: float) -> float:
            w = inner - 2 * CARD_PAD
            h = p.text(PAD + CARD_PAD, top, w, t("停下前的游戏画面"), p.font(14), ink3)
            shown = w * frame.height() / max(1, frame.width())
            if p.p is not None:
                p.p.drawImage(QRectF(PAD + CARD_PAD, top + h + 8, w, shown), frame)
            return h + 8 + shown

        y = _card(pen, y, inner, picture)

    y += pen.text(
        PAD,
        y,
        inner,
        t("由 YES-NK 生成 · 不含账号和电脑用户名"),
        pen.font(12),
        ink3,
        Qt.AlignmentFlag.AlignHCenter,
    )
    return y + PAD


def _card(pen: _Pen, y: float, inner: float, body) -> float:
    height = body(_Pen(None, pen.family), y + CARD_PAD)
    pen.round_rect(QRectF(PAD, y, inner, height + 2 * CARD_PAD), _c("card"), 14)
    if pen.p is not None:
        body(pen, y + CARD_PAD)
    return y + height + 2 * CARD_PAD + 12


def _rows(
    pen: _Pen, top: float, inner: float, rows: list[tuple[str, str, QColor | None]]
) -> float:
    ink = _c("ink")
    ink3 = _c("ink3")
    line = _c("line")
    key_width = 110.0
    x = float(PAD + CARD_PAD)
    value_width = inner - 2 * CARD_PAD - key_width
    used = 0.0
    f = pen.font(15)
    for index, (key, value, tone) in enumerate(rows):
        y = top + used
        height = (
            max(
                pen.text_height(key, f, key_width),
                pen.text_height(value, f, value_width),
            )
            + 12
        )
        pen.text(x, y + 6, key_width, key, f, ink3)
        pen.text(x + key_width, y + 6, value_width, value, f, tone or ink)
        if index < len(rows) - 1 and pen.p is not None:
            pen.p.setPen(QPen(line, 1))
            pen.p.drawLine(
                QPointF(x, y + height), QPointF(x + inner - 2 * CARD_PAD, y + height)
            )
        used += height
    return used


def _logs(pen: _Pen, top: float, inner: float, title: str, logs: list[dict[str, Any]]) -> float:
    ink2 = _c("ink2")
    ink3 = _c("ink3")
    bad_col = _c("badge_must_ink")
    x = float(PAD + CARD_PAD)
    width = inner - 2 * CARD_PAD
    used = pen.text(x, top, width, title, pen.font(14), ink3) + 8
    f = pen.font(13.5, mono=True)
    for entry in logs:
        moment = _local(float(entry.get("at") or 0))
        text = f"{moment:%H:%M:%S}  {entry.get('text') or ''}"
        if int(entry.get("count") or 1) > 1:
            text += "  " + tf("（重复 {n} 次）", n=entry["count"])
        colour = bad_col if int(entry.get("level") or 0) >= 30 else ink2
        used += pen.text(x, top + used, width, text, f, colour) + 3
    return used


def _reads(pen: _Pen, top: float, inner: float, reads: list[dict[str, Any]]) -> float:
    ink2 = _c("ink2")
    ink3 = _c("ink3")
    x = float(PAD + CARD_PAD)
    width = inner - 2 * CARD_PAD
    used = pen.text(x, top, width, t("停下前每个检查读到的"), pen.font(14), ink3) + 8
    f = pen.font(13.5, mono=True)
    for entry in reads:
        at_val = entry.get("at")
        prefix = f"{_local(float(at_val)):%H:%M:%S}  " if at_val else ""
        text = f"{prefix}{entry.get('key') or ''}：{entry.get('text') or ''}"
        used += pen.text(x, top + used, width, text, f, ink2) + 3
    return used


def step_text(entry: dict[str, Any], task: str = "") -> str:
    moment = _local(float(entry.get("at") or 0))
    name = str(entry.get("task") or "")
    text = str(entry.get("text") or "")
    if name and name != task:
        text = f"{t(name)} · {text}"
    return f"{moment:%H:%M:%S}  {text}"


def _steps(pen: _Pen, top: float, inner: float, steps: list[dict[str, Any]]) -> float:
    ink2 = _c("ink2")
    ink3 = _c("ink3")
    bad_col = _c("badge_must_ink")
    x = float(PAD + CARD_PAD)
    width = inner - 2 * CARD_PAD
    used = (
        pen.text(x, top, width, t("停下前走过的步骤（从早到晚）"), pen.font(14), ink3) + 8
    )
    f = pen.font(13.5, mono=True)
    for index, entry in enumerate(steps):
        colour = bad_col if index == len(steps) - 1 else ink2
        used += pen.text(x, top + used, width, step_text(entry), f, colour) + 3
    return used


def _strip(
    pen: _Pen,
    top: float,
    inner: float,
    shots: list[tuple[Any, QImage]],
    at: float,
) -> float:
    ink3 = _c("ink3")
    x = float(PAD + CARD_PAD)
    width = inner - 2 * CARD_PAD
    used = pen.text(x, top, width, t("停下前几秒（从早到晚）"), pen.font(14), ink3) + 8
    count = max(len(shots), problem_report.BEFORE_FRAMES)
    thumb = (width - STRIP_GAP * (count - 1)) / count
    tall = max(thumb * img.height() / max(1, img.width()) for _when, img in shots)
    f = pen.font(12.5)
    label = 0.0
    for index, (when, img) in enumerate(shots):
        left = x + index * (thumb + STRIP_GAP)
        shown = thumb * img.height() / max(1, img.width())
        if pen.p is not None:
            pen.p.drawImage(QRectF(left, top + used, thumb, shown), img)
        seconds = max(1, round(at - float(when or at))) if at and when else 0
        text = tf("{n} 秒前", n=seconds) if seconds else ""
        label = max(
            label,
            pen.text(
                left,
                top + used + tall + 4,
                thumb,
                text,
                f,
                ink3,
                Qt.AlignmentFlag.AlignHCenter,
            ),
        )
    return used + tall + 4 + label


def _family() -> list[str]:
    app = QGuiApplication.instance()
    if app is not None and app.font().families():
        return list(app.font().families())
    return list(quest_theme.font_families())


def render(record: dict[str, Any]) -> QImage:
    """将 ``yes_nk.tasks.problem_report`` 记录渲染为 820px @2x Retina ``QImage``。"""
    frame = QImage(record["frame_path"]) if record.get("frame_path") else None
    before: list[tuple[Any, QImage]] = [
        (item.get("at"), QImage(item["path"]))
        for item in record.get("before_paths") or []
        if isinstance(item, dict) and item.get("path")
    ]
    family = _family()
    height = _paint(_Pen(None, family), record, frame, before)
    image = QImage(
        round(WIDTH * SCALE),
        max(2, round(height * SCALE)),
        QImage.Format.Format_RGB32,
    )
    image.fill(_c("bg"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.scale(SCALE, SCALE)
    _paint(_Pen(painter, family), record, frame, before)
    painter.end()
    return image


def render_problem_image(record: dict[str, Any]) -> QImage:
    """渲染问题诊断长图（820px @2x Retina ``QImage``）。"""
    return render(record)


def desktop() -> Path:
    found = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation)
    return Path(found) if found else Path.home() / "Desktop"


def save_image(record: dict[str, Any], folder: Path | None = None) -> Path | None:
    """保存诊断长图到指定目录（默认桌面），失败返回 None。"""
    target_dir = folder or desktop()
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    path = target_dir / file_name(record)
    return path if render(record).save(str(path), "PNG") else None


def save_problem_image(
    record: dict[str, Any], path: str | Path | None = None
) -> Path:
    """保存诊断长图到 ``path``（文件或目录），返回实际写入的 PNG 路径。"""
    if path is None:
        target = desktop() / file_name(record)
    else:
        p = Path(path)
        target = (p / file_name(record)) if p.is_dir() or str(path).endswith(("/", "\\")) else p
    target.parent.mkdir(parents=True, exist_ok=True)
    if not render_problem_image(record).save(str(target), "PNG"):
        raise OSError(f"Failed to save problem image to {target}")
    return target


def copy_problem_image(record: dict[str, Any]) -> bool:
    """渲染诊断长图并写入系统剪贴板，成功返回 True。"""
    cb = QGuiApplication.clipboard()
    if cb is None:
        return False
    img = render_problem_image(record)
    if img.isNull():
        return False
    cb.setImage(img)
    return True


def copy_image(record: dict[str, Any]) -> bool:
    return copy_problem_image(record)


def copy_text(record: dict[str, Any]) -> None:
    cb = QGuiApplication.clipboard()
    if cb is not None:
        cb.setText(summary_text(record))


def full_log_text(record: dict[str, Any]) -> str | None:
    path = record.get("log_path")
    if not path:
        return None
    try:
        log = Path(path).read_text(encoding="utf-8")
    except OSError:
        return None
    parts = [summary_text(record)]
    steps = _steps_of(record)
    if steps:
        parts.append(
            "\n".join([t("停下前走过的步骤")] + [step_text(entry) for entry in steps])
        )
    reads = _reads_of(record)
    if reads:
        parts.append(
            "\n".join(
                [t("停下前每个检查读到的")]
                + [
                    (
                        f"{_local(float(r['at'])):%H:%M:%S}  " if r.get("at") else ""
                    )
                    + f"{r.get('key')}：{r.get('text')}"
                    for r in reads
                ]
            )
        )
    parts.append(t("完整记录（! = 警告）") + "\n" + log.rstrip("\n"))
    return "\n\n".join(parts) + "\n"


def save_full_log(record: dict[str, Any], folder: Path | None = None) -> Path | None:
    text = full_log_text(record)
    if text is None:
        return None
    path = (folder or desktop()) / full_log_name(record)
    try:
        path.write_text(text, encoding="utf-8")
    except OSError:
        return None
    return path
