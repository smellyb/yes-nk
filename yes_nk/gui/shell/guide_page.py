"""使用说明页：4 步左右切换卡片轮播（不依赖长文下拉），首次打开清除侧边栏「必看」徽标。"""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
from typing import Any

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QFont, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import QSizePolicy, QWidget

from yes_nk.compat.safe_json import write_text_atomic
from yes_nk.config import PROJECT_ROOT
from yes_nk.gui import theme
from yes_nk.gui.shell import motion
from yes_nk.gui.shell.page import Page, pill
from yes_nk.gui.shell.widgets import (
    Button,
    Card,
    IconTile,
    Inset,
    Segmented,
    Separator,
    Text,
    hbox,
    vbox,
)

SEEN_FILE = PROJECT_ROOT / "configs" / "guide_seen.json"
SEEN_KEY = "guide_seen"


def seen(key: str = SEEN_KEY, path: Path | None = None) -> bool:
    """检查使用说明（或指定引导键）是否已阅读过。"""
    target = path or SEEN_FILE
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return bool(data.get(key)) if isinstance(data, dict) else False
    except (OSError, ValueError, AttributeError):
        return False


def mark_seen(key: str = SEEN_KEY, path: Path | None = None) -> None:
    """原子写入已读标记，防止断电损坏配置。"""
    target = path or SEEN_FILE
    try:
        try:
            marks = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            marks = {}
        if not isinstance(marks, dict):
            marks = {}
        marks[key] = True
        target.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(target, json.dumps(marks, ensure_ascii=False, indent=2))
    except OSError:
        pass


class StepNumber(QWidget):
    """紫色圆底步骤序号徽章。"""

    def __init__(self, number: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._number = str(number)
        self.setFixedSize(26, 26)
        theme.on_theme_changed(self, self.update)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color("primary"))
        painter.drawEllipse(QRectF(self.rect()))
        font = QFont(self.font())
        font.setPixelSize(13)
        theme.strong(font, digits=True)
        painter.setFont(font)
        painter.setPen(theme.color("on_primary"))
        painter.drawText(QRectF(self.rect()), Qt.AlignmentFlag.AlignCenter, self._number)


class StepCard(Card):
    """单页引导卡片：主图标 + 标题 + 副标题 + 图示高亮块 + 精简要点 + 快捷跳转。"""

    def __init__(
        self,
        step_num: int,
        icon_name: str,
        kind: str,
        title: str,
        desc: str,
        *,
        tag: str = "",
        tag_tone: str | None = None,
    ) -> None:
        super().__init__()
        outer = vbox(self, (20, 16, 20, 18), 12)
        head = hbox(None, (0, 0, 0, 0), 12)
        head.addWidget(StepNumber(step_num), 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(IconTile(icon_name, 38, 20, kind=kind), 0, Qt.AlignmentFlag.AlignVCenter)
        texts = vbox(None, (0, 0, 0, 0), 2)
        self.title = Text(title, "card_title", elide=True)
        texts.addWidget(self.title)
        texts.addWidget(Text(desc, "card_desc", wrap=True))
        head.addLayout(texts, 1)
        if tag:
            head.addWidget(pill(tag, tag_tone), 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(head)
        outer.addWidget(Separator())
        self.column = vbox(None, (0, 0, 0, 0), 10)
        outer.addLayout(self.column, 1)

    def edge_colour(self):
        return theme.color("line2")


class Slides(QWidget):
    """横向滑动卡片容器：单屏仅显示当前步骤卡片。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.cards: list[QWidget] = []
        self.index = 0
        self._offset = motion.Tween(self, self._place, 260, 0.0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def add(self, card: QWidget) -> None:
        card.setParent(self)
        self.cards.append(card)
        self._place()

    def go(self, index: int) -> None:
        if not self.cards:
            return
        target = max(0, min(index, len(self.cards) - 1))
        if target != self.index:
            self.index = target
            self._offset.go(float(target))

    def sizeHint(self) -> QSize:
        heights = [card.sizeHint().height() for card in self.cards] or [320]
        return QSize(620, max(320, min(390, max(heights))))

    def minimumSizeHint(self) -> QSize:
        heights = [card.minimumSizeHint().height() for card in self.cards] or [260]
        return QSize(320, max(260, min(340, max(heights))))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place()

    def _place(self) -> None:
        width, gap = self.width(), 24
        for number, card in enumerate(self.cards):
            x = round((number - float(self._offset.value)) * (width + gap))
            card.setGeometry(x, 0, width, self.height())
            card.setVisible(-width - gap < x < width + gap)


class Dots(QWidget):
    """底部页面圆点指示器，支持点击直达对应步骤。"""

    def __init__(
        self, count: int, on_pick: Callable[[int], None], parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._count = count
        self._index = 0
        self._on_pick = on_pick
        self.setFixedSize(count * 14 + 18, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        theme.on_theme_changed(self, self.update)

    def set_index(self, index: int) -> None:
        self._index = index
        self.update()

    def _rects(self) -> list[QRectF]:
        rects: list[QRectF] = []
        x = 0.0
        for number in range(self._count):
            width = 20.0 if number == self._index else 8.0
            rects.append(QRectF(x, 6, width, 8))
            x += width + 6
        return rects

    def mouseReleaseEvent(self, event) -> None:
        for number, rect in enumerate(self._rects()):
            if rect.adjusted(-3, -6, 3, 6).contains(event.position()):
                self._on_pick(number)
                return
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        for number, rect in enumerate(self._rects()):
            on = number == self._index
            painter.setBrush(theme.color("primary") if on else theme.color("line2"))
            painter.drawRoundedRect(rect, 4, 4)


class GuidePage(Page):
    """4 步卡片式新手引导：无纵向长滚动，首次显示自动清除侧边栏「必看」徽标。"""

    interval = 60000
    TOPICS: tuple[tuple[str, str], ...] = (
        ("screen", "1. 画面准备"),
        ("wegame", "2. 启停与防抢"),
        ("clone", "3. 桌面分身"),
        ("troubleshoot", "4. 排查回报"),
    )

    def __init__(
        self,
        navigate: Callable[[str], None] | None = None,
        sidebar: Any = None,
        on_seen: Callable[[], None] | None = None,
        seen_file: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            "shellGuide",
            "使用说明",
            "首次使用先花 1 分钟浏览 4 个核心步骤（支持 ← / → 键盘翻页）",
            parent,
        )
        self._navigate = navigate
        self._sidebar = sidebar
        self._on_seen = on_seen
        self._seen_file = seen_file
        self._topic_keys = [key for key, _label in self.TOPICS]

        self.tabs = Segmented(
            self._topic_keys,
            self._topic_keys[0],
            labels=dict(self.TOPICS),
        )
        self.tabs.changed.connect(self._show_topic)
        self.body.addWidget(self.tabs, 0, Qt.AlignmentFlag.AlignLeft)

        self.slides = Slides()
        self._build_steps()
        self.body.addWidget(self.slides, 1)

        nav = hbox(None, (0, 0, 0, 0), 10)
        self.back = Button("上一步", "secondary", "chevron-left", on_click=lambda: self.go(-1))
        self.next = Button("下一步", "secondary", "chevron-right", on_click=lambda: self.go(1))
        self.dots = Dots(len(self.slides.cards), self.show_card)
        self.count = Text("", "muted")
        nav.addStretch(1)
        nav.addWidget(self.back)
        nav.addWidget(self.dots, 0, Qt.AlignmentFlag.AlignVCenter)
        nav.addWidget(self.next)
        nav.addSpacing(4)
        nav.addWidget(self.count, 0, Qt.AlignmentFlag.AlignVCenter)
        nav.addStretch(1)
        self.body.addLayout(nav)

        for key, step in ((Qt.Key.Key_Left, -1), (Qt.Key.Key_Right, 1)):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda s=step: self.go(s))

        self.show_card(0)
        if self._sidebar is not None and "guide" in getattr(self._sidebar, "items", {}):
            if not seen(path=self._seen_file):
                self._sidebar.items["guide"].set_badge("必看", "must")

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.mark_as_read()

    def mark_as_read(self) -> None:
        mark_seen(path=self._seen_file)
        if self._sidebar is not None:
            if hasattr(self._sidebar, "set_badge"):
                self._sidebar.set_badge("guide", "")
            elif "guide" in getattr(self._sidebar, "items", {}):
                self._sidebar.items["guide"].set_badge("")
        if callable(self._on_seen):
            self._on_seen()

    def go(self, step: int) -> None:
        self.show_card(self.slides.index + step)

    def show_card(self, index: int) -> None:
        self.slides.go(index)
        idx = self.slides.index
        self.dots.set_index(idx)
        self.back.setEnabled(idx > 0)
        self.next.setEnabled(idx < len(self.slides.cards) - 1)
        self.count.set_text(f"{idx + 1} / {len(self.slides.cards)}")
        self.tabs.set_value(self._topic_keys[idx])

    def _show_topic(self, topic: str) -> None:
        if topic in self._topic_keys:
            self.show_card(self._topic_keys.index(topic))

    def _go(self, key: str) -> None:
        if callable(self._navigate):
            self._navigate(key)

    def _add_step(
        self,
        step_num: int,
        icon_name: str,
        kind: str,
        title: str,
        desc: str,
        *,
        tag: str = "",
        tag_tone: str | None = None,
        hero_icon: str,
        hero_title: str,
        bullets: tuple[str, ...],
        actions: tuple[tuple[str, str, str], ...] = (),
    ) -> None:
        card = StepCard(
            step_num, icon_name, kind, title, desc, tag=tag, tag_tone=tag_tone
        )
        banner = Inset()
        b_row = hbox(banner, (14, 12, 14, 12), 12)
        b_row.addWidget(IconTile(hero_icon, 44, 22, kind=kind), 0, Qt.AlignmentFlag.AlignVCenter)
        b_txt = vbox(None, (0, 0, 0, 0), 2)
        b_txt.addWidget(Text(hero_title, "h3", wrap=True))
        b_txt.addWidget(Text(desc, "muted", wrap=True))
        b_row.addLayout(b_txt, 1)
        card.column.addWidget(banner)

        for line in bullets:
            row = hbox(None, (0, 0, 0, 0), 8)
            row.addWidget(Text("•", "guide"), 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(Text(line, "guide", wrap=True), 1)
            card.column.addLayout(row)

        if actions:
            btn_row = hbox(None, (0, 4, 0, 0), 8)
            for label, icon, nav_key in actions:
                btn_row.addWidget(
                    Button(
                        label,
                        "secondary",
                        icon,
                        "sm",
                        on_click=lambda k=nav_key: self._go(k),
                    )
                )
            btn_row.addStretch(1)
            card.column.addLayout(btn_row)

        card.column.addStretch(1)
        self.slides.add(card)

    def _build_steps(self) -> None:
        self._add_step(
            1,
            "maximize-2",
            "claim",
            "游戏画面准备",
            "保持严格 16:9 画面比例并关闭屏幕叠加层，识别率才能稳定接近 100%",
            tag="必看",
            tag_tone="must",
            hero_icon="gamepad-2",
            hero_title="推荐 1920×1080（分身无边框）或 1600×900（主桌面窗口化）",
            bullets=(
                "桌面分身内建议使用 1920×1080 无边框全屏，主桌面建议 1600×900 或 1280×720 窗口化",
                "请关闭显卡滤镜、RTSS / Afterburner / Lossless Scaling 等 FPS 悬浮层",
                "若开启了 Windows HDR 导致画面偏色，请在「设置」或首页保持 HDR 兼容抓图",
            ),
            actions=(("前往设置", "settings", "settings"),),
        )
        self._add_step(
            2,
            "play",
            "grow",
            "WeGame 与日常启停",
            "点击「一键日常」即可自动串联 22 条 NIKKE 流水线，随时可安全中断",
            tag="最常用",
            tag_tone="run",
            hero_icon="list-checks",
            hero_title="主桌面运行中动键鼠会自动让权，支持全局热键一键暂停 / 停止",
            bullets=(
                "先打开 WeGame 与《胜利女神：新的希望》停在大厅，或在设置中配置游戏路径自动拉起",
                "主桌面模式执行期间请勿移动鼠标或敲击键盘，检测到人为操作会自动安全停下",
                "需要调整哪些日常要跑、参数阈值多少，随时在「任务设定」中开关与微调",
            ),
            actions=(
                ("打开任务设定", "list-checks", "tasks"),
                ("回到首页", "house", "home"),
            ),
        )
        self._add_step(
            3,
            "monitor",
            "trade",
            "桌面分身后台挂机",
            "Windows 10/11 专业版可在独立虚拟桌面里跑日常，缩小窗口也不抢键鼠",
            tag="推荐",
            tag_tone="ok",
            hero_icon="monitor",
            hero_title="游戏在分身会话内 1920×1080 运行，主桌面看视频/办公互不干扰",
            bullets=(
                "首次使用前在「桌面分身」页完成一键环境自检与初始化设定",
                "首次登录分身请输入 Windows 账户开机密码（注意不是 PIN 码），勾选记住即可",
                "分身内正在运行日常时，首页和侧栏会实时同步当前步骤与进度条",
            ),
            actions=(("查看桌面分身", "monitor", "clone"),),
        )
        self._add_step(
            4,
            "bug",
            "fight",
            "遇到卡住怎么办",
            "失败或手动停止后自动保存卡点截图与前 5 帧动作，一眼看清卡在哪里",
            hero_icon="file-text",
            hero_title="支持 820px @2x 诊断长图一键复制，以及脱敏日志 ZIP 一键回报 GitHub",
            bullets=(
                "在「今日报表」查看今日各项目完成状态、耗时与捕获截图",
                "在「问题回报」选中对应运行记录，点击「复制诊断长图」或「一键打包回报 GitHub」",
                "需要实时画面抓帧、坐标拾取或键鼠探针测试，可打开「调试工具」排查",
            ),
            actions=(
                ("查看今日报表", "file-text", "report"),
                ("打开问题回报", "bug", "problem"),
                ("调试工具", "stethoscope", "debug"),
            ),
        )
