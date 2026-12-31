"""Сборка глобальной таблицы стилей QSS на основе токенов silven.theme."""
from __future__ import annotations


def build_stylesheet(theme_mod) -> str:
    """Стили всего интерфейса (собираются заново при смене цветов)."""
    from PySide6.QtGui import QColor

    t = theme_mod
    rgba = t.rgba
    _rgba = t.rgba
    settings_bg = QColor(t.PANEL).darker(130).name()
    danger_hi = QColor(t.DANGER).lighter(115).name()
    return f"""
QWidget {{ outline: none; }}
QToolTip {{
    color: {t.TEXT}; background: {t.ELEVATED}; {t.POPUP_FRAME} padding: 4px 8px;
}}

/* ---------- кнопки (общие) ---------- */
QPushButton {{
    color: {t.TEXT}; background: {t.ELEVATED}; border: none; border-radius: 7px;
    padding: 6px 14px; min-height: 18px;
}}
QPushButton:hover {{ background: {t.ELEVATED_HI}; }}
QPushButton:pressed {{ background: #48484a; }}
QPushButton:disabled {{ color: {t.TERTIARY}; background: #242426; }}
QPushButton[primary="true"] {{ background: {t.ACCENT}; color: #ffffff; font-weight: 600; }}
QPushButton[primary="true"]:hover {{ background: {t.ACCENT_HI}; }}
QPushButton[primary="true"]:disabled {{ background: {rgba(t.ACCENT, 0.28)}; color: {rgba(t.TEXT, 0.50)}; }}
QPushButton[danger="true"] {{ color: {t.DANGER}; }}
QPushButton[danger="true"]:disabled {{ color: {t.TERTIARY}; }}
QPushButton[flat="true"] {{ background: transparent; color: {t.ACCENT}; padding: 6px 8px; }}
QPushButton[flat="true"]:hover {{ background: {rgba(t.ACCENT, 0.14)}; }}

/* ---------- поля и списки ---------- */
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {{
    color: {t.TEXT}; background: rgba(255, 255, 255, 0.045); border: 1px solid rgba(255, 255, 255, 0.11);
    border-radius: 7px; padding: 4px 10px; min-height: 20px; selection-background-color: {t.ACCENT};
}}
QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
    background: rgba(255, 255, 255, 0.085); border-color: rgba(255, 255, 255, 0.22);
}}
QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
    color: {t.TERTIARY}; background: rgba(255, 255, 255, 0.02); border-color: rgba(255, 255, 255, 0.05);
}}
QComboBox::drop-down {{ border: none; width: 20px; }}
QComboBox::down-arrow {{ image: none; width: 0; }}
QComboBox QAbstractItemView {{
    background: {t.PANEL}; color: {t.TEXT}; border: 1px solid {_rgba(t.ACCENT, 0.55)};
    border-radius: 8px; padding: 4px; selection-background-color: {t.ACCENT}; selection-color: #ffffff;
}}
QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{ width: 0; border: none; }}

QMenu {{
    background: {t.ELEVATED}; color: {t.TEXT}; {t.POPUP_FRAME} padding: 5px;
}}
/* Панель просмотра фото */
#PhotoToolbar, #PhotoEditBar {{ background: {_rgba(t.PANEL, t.PANEL_ALPHA + 0.02)}; border: 1px solid rgba(255,255,255,0.09);
                 border-radius: 18px; }}
#TextOptionsPopup {{ background: transparent; border: none; }}
#PhotoToolbar QToolButton, #PhotoEditBar QToolButton, #TextOptionsPopup QToolButton {{ color: {t.TEXT}; background: transparent; border: none;
                             border-radius: 8px; padding: 5px 7px; min-width: 18px; }}
#PhotoEditBar QToolButton#PhotoEditButton {{ min-width: 18px; max-width: 18px; padding: 5px 6px; }}
#PhotoEditBar QToolButton#PhotoSplitButton {{ padding: 5px 17px 5px 7px; }}
#PhotoToolbar QToolButton:hover, #PhotoEditBar QToolButton:hover, #TextOptionsPopup QToolButton:hover {{ background: rgba(255,255,255,0.10); }}
#PhotoToolbar QToolButton:checked, #PhotoEditBar QToolButton:checked {{ background: {t.ACCENT}; color: #ffffff; }}
#PhotoEditBar QFrame#PhotoPillGroup {{ background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.07); border-radius: 9px; }}
#PhotoEditBar QFrame#PhotoPillGroup QToolButton {{ border-radius: 7px; padding: 4px 6px; }}
#PhotoEditBar QFrame#PhotoPillGroup QToolButton#PhotoEditButton {{ min-width: 16px; max-width: 16px; padding: 4px 5px; }}
#PhotoEditBar QFrame#PhotoPillGroup QToolButton:checked,
#PhotoEditBar QToolButton[pillOption="true"]:checked,
#TextOptionsPopup QToolButton:checked {{ background: rgba(255,255,255,0.20); color: #ffffff; }}
#PhotoEditBar QFrame#PhotoPillGroup QToolButton[layerTab="true"]:checked {{ background: {t.ACCENT}; color: #ffffff; }}
#TextOptionsPopup QToolButton#TextPresetBtn {{ background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08); border-radius: 9px; padding: 6px 8px; }}
#TextOptionsPopup QToolButton#TextPresetBtn:hover {{ background: rgba(255,255,255,0.11); border-color: rgba(255,255,255,0.16); }}
#PhotoToolbar QToolButton:disabled, #PhotoEditBar QToolButton:disabled, #TextOptionsPopup QToolButton:disabled {{ color: #48484a; }}
#PhotoToolbar QLabel#PhotoCounter, #PhotoEditBar QLabel#PhotoCounter, #TextOptionsPopup QLabel#PhotoCounter {{ color: {t.SECONDARY}; }}
#PhotoToolbar QFrame#PhotoSep, #PhotoEditBar QFrame#PhotoSep {{ background: rgba(255,255,255,0.20); }}
#PhotoEditBar QFrame#PhotoInnerSep {{ background: rgba(255,255,255,0.14); }}
#PhotoEditBar QFrame#PhotoRowSep, #TextOptionsPopup QFrame#PhotoRowSep {{ background: rgba(255,255,255,0.10); }}

/* Меню программы: окно прозрачное, скруглённый фон рисуем сами (widgets.RoundMenu) */
RoundMenu {{ border: 1px solid #48484a; border-radius: 10px; }}
QMenu::item {{ padding: 6px 26px 6px 12px; border-radius: 6px; margin: 1px 0; }}
QMenu::item:selected {{ background: {t.ACCENT}; color: #ffffff; }}
QMenu::item:disabled {{ color: {t.TERTIARY}; background: transparent; }}
QMenu::separator {{ height: 1px; background: {t.SEPARATOR}; margin: 5px 8px; }}
QMenu::indicator {{ width: 0; }}
QMenu::item:checked {{ color: {t.ACCENT_HI}; font-weight: 600; }}
QMenu::item:checked:selected {{ color: #ffffff; }}

QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 14px; margin: 2px 3px 2px 3px; }}
QScrollBar::handle:vertical {{ background: #55555a; border-radius: 4px; min-height: 36px; }}
QScrollBar::handle:vertical:hover {{ background: #76767d; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QMessageBox {{ background: {t.SURFACE}; }}
QMessageBox QLabel {{ color: {t.TEXT}; }}
QCheckBox {{ color: {t.SECONDARY}; spacing: 8px; }}
QCheckBox:disabled {{ color: {t.TERTIARY}; }}
QCheckBox::indicator {{
    width: 16px; height: 16px; border-radius: 4px; background: {t.ELEVATED};
    border: 1px solid #48484a;
}}
QCheckBox::indicator:checked {{ background: {t.ACCENT}; border-color: {t.ACCENT}; }}
QCheckBox::indicator:disabled {{ background: #222225; border-color: #343438; }}
#SettingsDialog QCheckBox {{ color: {t.TEXT}; }}
#SettingsDialog QCheckBox:disabled {{ color: {t.TERTIARY}; }}

/* ---------- нижний блок ---------- */
#Bottom {{ background: {t.PANEL}; border-top: 1px solid #000000; }}
/* «Стекло» (настройка Translucent window): размытый рабочий стол за окном,
   нижние панели — полупрозрачные скруглённые плашки, как в просмотре фото */
#Central[glass="false"] {{ background: {t.PANEL}; }}
#Central[glass="true"] {{ background: {_rgba(t.TINT, t.TINT_ALPHA)}; }}
#Central[restoring="true"] {{ background: #101115; }}
#Central[pip="true"] {{ background: #101115; }}
#Central[glass="true"] #Bottom {{ background: transparent; border: none; }}
#Central[glass="true"] #ControlBar {{
    background: {_rgba(t.PANEL, t.PANEL_ALPHA)}; border: 1px solid rgba(255,255,255,0.08); border-radius: 8px;
}}
#Central[glass="true"] #EditBar {{
    background: {_rgba(t.PANEL, t.PANEL_ALPHA - 0.10)}; border: 1px solid rgba(255,255,255,0.07); border-radius: 8px;
}}
#Bottom[hud="true"] {{ background: transparent; border: none; }}
/* Полный экран: те же плашки, что и в «стекле», только поверх видео */
#Bottom[hud="true"] #ControlBar {{
    background: {_rgba(t.PANEL, t.PANEL_ALPHA + 0.04)}; border: 1px solid rgba(255,255,255,0.10); border-radius: 8px;
}}
#Bottom[hud="true"] #ControlBar[mini="true"] {{
    background: rgba(18,19,24,0.86); border: 1px solid rgba(255,255,255,0.16); border-radius: 8px;
}}
#Bottom[hud="true"] #EditBar {{
    background: {_rgba(t.PANEL, t.PANEL_ALPHA - 0.02)}; border: 1px solid rgba(255,255,255,0.09); border-radius: 8px;
}}
#ControlBar, #EditBar {{ background: transparent; }}

#ControlBar QToolButton {{
    color: {t.TEXT}; background: transparent; border: none; border-radius: 5px;
    padding: 2px 5px; min-width: 18px; min-height: 20px;
}}
#ControlBar QToolButton:hover {{ background: rgba(255,255,255,0.08); }}
#ControlBar QToolButton:pressed {{ background: rgba(255,255,255,0.14); }}
#ControlBar QToolButton:checked {{ color: {t.ACCENT}; }}
#ControlBar QToolButton:disabled {{ color: #48484a; }}
#ControlBar QToolButton::menu-indicator {{ image: none; width: 0; }}
#ControlBar[mini="true"] QToolButton {{ padding: 0px; }}
#ControlBar QToolButton#PlayButton {{ padding: 0; border: none; background: transparent; }}
#ControlBar QToolButton#SkipButton {{ min-width: 34px; max-width: 34px; padding: 2px 2px; font-size: 12px; }}
#ControlBar[mini="true"] QToolButton#SkipButton {{ min-width: 30px; max-width: 30px; padding: 2px; }}
#ControlBar[mini="true"] QToolButton#FileNavButton {{ padding: 0px; }}
#ControlBar QToolButton#FrameButton {{ color: {t.TEXT}; font-size: 12px; padding: 2px 7px; }}
#ControlBar QToolButton#FrameButton:hover {{ color: {t.TEXT}; }}
#ControlBar QToolButton#FileNavButton {{ color: {t.TEXT}; padding: 2px 5px; }}
#ControlBar QToolButton#FileNavButton:hover {{ color: {t.TEXT}; }}
#ControlBar QToolButton#FileNavButton:disabled {{ color: #74747a; }}
#ControlBar QToolButton#SpeedButton {{ font-weight: 600; padding: 2px 0px; }}
#ControlBar QToolButton#SpeedButton[changed="true"] {{ color: {t.ACCENT}; }}
#ControlBar QToolButton#MoreButton[changed="true"] {{ color: {t.ACCENT}; }}
#ControlBar QToolButton#SubsButton {{
    font-size: 10px; font-weight: 700; color: {t.TEXT};
    border: 1.5px solid {t.SECONDARY}; border-radius: 4px; padding: 0 4px; min-width: 16px; min-height: 14px; margin: 4px 4px;
}}
#ControlBar QToolButton#SubsButton[active="true"] {{ border-color: {t.ACCENT}; }}
#ControlBar QToolButton#SubsButton:hover {{ background: rgba(255,255,255,0.08); }}
#ControlBar QToolButton#AbButton {{ font-weight: 600; color: {t.TEXT}; }}
#ControlBar QToolButton#AbButton[state="a"], #ControlBar QToolButton#AbButton[state="ab"] {{ color: {t.LOOP}; }}
#ControlBar QLabel#Time {{ color: {t.SECONDARY}; font-size: 11px; }}
#ControlBar QLabel#Time:hover {{ color: {t.TEXT}; }}

/* ---------- панель монтажа ---------- */
#EditBar {{ border-bottom: 1px solid rgba(255,255,255,0.06); }}
#EditCard {{
    background: rgba(255,255,255,0.038); border: 1px solid rgba(255,255,255,0.08);
    border-radius: 10px;
}}
#EditCard QLabel {{ color: {t.SECONDARY}; background: transparent; }}
#EditCard QLabel#CardTitle {{ font-size: 10px; font-weight: 700; color: {t.SECONDARY}; }}
#EditCard QLabel#CardHint {{ color: {t.TERTIARY}; font-size: 11px; }}
#EditCard QPushButton {{
    background: rgba(255, 255, 255, 0.065); border: 1px solid rgba(255, 255, 255, 0.10);
    color: {t.TEXT}; padding: 0 12px; min-height: 26px; max-height: 26px; border-radius: 7px;
}}
#EditCard QPushButton:hover {{
    background: rgba(255, 255, 255, 0.115); border-color: rgba(255, 255, 255, 0.18);
}}
#EditCard QPushButton:pressed {{
    background: rgba(255, 255, 255, 0.16);
}}
#EditCard QPushButton:disabled {{
    color: {t.TERTIARY}; background: rgba(255, 255, 255, 0.025); border-color: rgba(255, 255, 255, 0.05);
}}
#EditCard QPushButton[primary="true"] {{
    background: {t.ACCENT}; border: 1px solid {_rgba(t.ACCENT_HI, 0.45)}; color: #ffffff; font-weight: 600;
}}
#EditCard QPushButton[primary="true"]:hover {{ background: {t.ACCENT_HI}; }}
#EditCard QPushButton[primary="true"]:disabled {{
    background: #1c3a5c; border-color: transparent; color: #7f9bbb;
}}
#EditCard QPushButton[role="selector"] {{
    background: rgba(255, 255, 255, 0.035); border: 1px solid rgba(255, 255, 255, 0.11);
    color: {t.TEXT};
}}
#EditCard QPushButton[role="selector"]:hover {{
    background: rgba(255, 255, 255, 0.075); border-color: rgba(255, 255, 255, 0.22);
}}
#EditCard QPushButton[role="selector"]:pressed {{
    background: rgba(255, 255, 255, 0.11);
}}
#EditCard QPushButton[role="selector"]:disabled {{
    background: rgba(255, 255, 255, 0.02); border-color: rgba(255, 255, 255, 0.05); color: {t.TERTIARY};
}}
#EditCard QPushButton::menu-indicator {{ image: none; width: 0; }}
#EditCard QPushButton#TrimTime {{
    background: transparent; border: none; color: {t.TRIM}; padding: 2px 2px; font-weight: 600;
    min-height: 0; max-height: 16777215px;
}}
#EditCard QPushButton#TrimTime:hover {{ text-decoration: underline; }}
#EditCard QPushButton#TrimTime:disabled {{ color: {t.TERTIARY}; font-weight: 400; }}
#EditCard QPushButton#SlowMark {{
    color: {t.SLOW}; background: {_rgba(t.SLOW, 0.10)}; border: 1px solid {_rgba(t.SLOW, 0.26)};
}}
#EditCard QPushButton#SlowMark:hover {{
    background: {_rgba(t.SLOW, 0.18)}; border-color: {_rgba(t.SLOW, 0.42)};
}}
#EditCard QPushButton#SlowMark[pending="true"] {{ background: {t.SLOW}; border-color: {t.SLOW}; color: #000000; font-weight: 600; }}
#EditCard QPushButton#LinkButton {{
    background: transparent; border: none; color: {t.ACCENT}; padding: 2px 8px 2px 0;
    min-height: 0; max-height: 16777215px; text-align: left;
}}
#EditCard QPushButton#LinkButton:hover {{ text-decoration: underline; background: transparent; }}
#EditCard QPushButton#LinkButton:disabled {{ color: {t.TERTIARY}; }}
#EditCard QProgressBar {{ background: {t.ELEVATED}; border: none; border-radius: 3px; }}
#EditCard QProgressBar::chunk {{ background: {t.ACCENT}; border-radius: 3px; }}
#EditCard QToolButton#NudgeButton {{
    color: {t.SECONDARY}; background: transparent; border: none; border-radius: 6px;
    font-size: 15px; padding: 0 2px; min-width: 18px; min-height: 28px;
}}
#EditCard QToolButton#NudgeButton:hover {{ color: {t.TEXT}; background: rgba(255,255,255,0.10); }}
#EditCard QToolButton#NudgeButton:pressed {{ background: rgba(255,255,255,0.18); }}
#EditCard QPushButton#CutMark {{
    color: {t.DANGER}; background: {_rgba(t.DANGER, 0.10)}; border: 1px solid {_rgba(t.DANGER, 0.26)};
}}
#EditCard QPushButton#CutMark:hover {{
    background: {_rgba(t.DANGER, 0.18)}; border-color: {_rgba(t.DANGER, 0.42)};
}}
#EditCard QPushButton#CutMark[pending="true"] {{ background: {t.DANGER}; border-color: {t.DANGER}; color: #ffffff; font-weight: 600; }}
#EditCard QLabel#CardText {{ color: {t.TEXT}; }}
#EditBar QLabel#Summary {{ color: {t.SECONDARY}; }}
#EditBar QPushButton#HeaderLink, #EditBar QPushButton#HeaderDanger {{
    background: transparent; padding: 2px 4px; min-height: 0; color: {t.ACCENT};
}}
#EditBar QPushButton#HeaderDanger {{ color: {t.DANGER}; }}
#EditBar QPushButton#HeaderLink:hover, #EditBar QPushButton#HeaderDanger:hover {{
    text-decoration: underline; background: transparent;
}}
#EditBar QPushButton#HeaderLink:disabled, #EditBar QPushButton#HeaderDanger:disabled {{ color: {t.TERTIARY}; }}
#EditCard QPushButton:checked {{ background: {t.ELEVATED_HI}; color: {t.SUCCESS}; }}
#EditCard QPushButton#CropButton {{
    color: {t.SUCCESS}; background: {_rgba(t.SUCCESS, 0.10)}; border: 1px solid {_rgba(t.SUCCESS, 0.26)};
}}
#EditCard QPushButton#CropButton:hover {{
    background: {_rgba(t.SUCCESS, 0.18)}; border-color: {_rgba(t.SUCCESS, 0.42)};
}}
#EditCard QPushButton#CropButton[active="true"] {{ background: {t.SUCCESS}; border-color: {t.SUCCESS}; color: #000000; font-weight: 600; }}
#EditCard QPushButton#SizeClearButton {{
    background: transparent; color: {t.TERTIARY}; border: none; border-radius: 9px;
    padding: 0; font-size: 11px; font-weight: bold; min-width: 18px; max-width: 18px;
    min-height: 18px; max-height: 18px;
}}
#EditCard QPushButton#SizeClearButton:hover {{
    background: rgba(255, 255, 255, 0.16); color: {t.TEXT};
}}
#EditCard QPushButton#SizeClearButton:pressed {{
    background: rgba(255, 255, 255, 0.28); color: {t.TEXT};
}}
#Notice {{
    background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08);
    border-radius: 10px;
}}
#Notice[kind="error"] {{ border-color: rgba(255,69,58,0.45); background: rgba(255,69,58,0.08); }}
#Notice QLabel#NoticeTitle {{ color: {t.TEXT}; font-weight: 600; }}
#Notice QLabel#NoticeDetail {{ color: {t.SECONDARY}; font-size: 11px; }}
#Notice QPushButton#NoticeButton {{ padding: 4px 12px; }}
#Notice QToolButton#NoticeClose {{
    color: {t.SECONDARY}; background: transparent; border: none; border-radius: 5px; padding: 2px 6px;
}}
#Notice QToolButton#NoticeClose:hover {{ color: {t.TEXT}; background: rgba(255,255,255,0.08); }}
#Notice QProgressBar {{ background: rgba(255,255,255,0.08); border: none; border-radius: 3px; }}
#Notice QProgressBar::chunk {{ background: {t.ACCENT}; border-radius: 3px; }}
#EditBar QLabel#Status {{ color: {t.TEXT}; }}
#EditBar QLabel#Status[error="true"] {{ color: {t.DANGER}; }}
#EditBar QPushButton#LinkButton {{
    background: transparent; border: none; color: {t.ACCENT}; padding: 2px 0; min-height: 0; max-height: 16777215px;
}}
#EditBar QPushButton#LinkButton:hover {{ text-decoration: underline; background: transparent; }}
#EditBar QProgressBar {{ background: {t.ELEVATED}; border: none; border-radius: 2px; }}
#EditBar QProgressBar::chunk {{ background: {t.ACCENT}; border-radius: 2px; }}
#ControlBar QLabel#HoverTime {{
    color: #ffffff; background: rgba(60,60,64,0.95); border-radius: 4px;
    padding: 1px 6px; font-size: 11px; font-weight: 600;
}}

/* ---------- заставка ---------- */
#Placeholder {{ background: {t.BG}; }}
#Placeholder QLabel#Title {{ color: {t.TEXT}; font-size: 26px; font-weight: 600; }}
#Placeholder QLabel#Hint {{ color: {t.SECONDARY}; font-size: 13px; }}
#Placeholder QLabel#Error {{ color: {t.DANGER}; }}
#Placeholder QLabel#RecentHeader {{ color: {t.SECONDARY}; font-size: 11px; font-weight: 600; }}
#Placeholder QPushButton[primary="true"] {{ padding: 8px 22px; font-size: 13px; border-radius: 8px; }}
#RecentList {{ background: rgba(28, 28, 32, 0.78); border-radius: 10px; }}
#RecentItem {{ background: transparent; border-radius: 7px; }}
#RecentItem:hover {{ background: rgba(255, 255, 255, 0.08); }}

/* ---------- настройки ---------- */
#SettingsDialog {{ background: {settings_bg}; }}
#SettingsDialog QLabel#SectionTitle {{
    color: {t.SECONDARY}; font-size: 11px; font-weight: 600; letter-spacing: 0.5px; padding: 0 0 2px 14px;
}}
#Card {{
    background: rgba(255, 255, 255, 0.045);
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 11px;
}}
#Segmented {{
    background: rgba(255, 255, 255, 0.05);
    border: 1px solid rgba(255, 255, 255, 0.09);
    border-radius: 8px;
}}
#Segmented QPushButton#SegmentButton {{
    background: transparent; border: 1px solid transparent; border-radius: 6px;
    padding: 4px 16px; min-height: 18px; color: {t.SECONDARY}; font-weight: 600;
}}
#Segmented QPushButton#SegmentButton:hover:!checked {{
    color: {t.TEXT}; background: rgba(255, 255, 255, 0.06);
}}
#Segmented QPushButton#SegmentButton:checked {{
    background: {_rgba(t.ACCENT, 0.34)};
    border: 1px solid {_rgba(t.ACCENT, 0.58)};
    color: #ffffff; font-weight: 600;
}}
#SubSegmented {{
    background: rgba(255, 255, 255, 0.035);
    border: 1px solid rgba(255, 255, 255, 0.07);
    border-radius: 7px;
}}
#SubSegmented QPushButton#SegmentButton {{
    background: transparent; border: 1px solid transparent; border-radius: 5px;
    padding: 2px 14px; min-height: 16px; font-size: 12px; color: {t.SECONDARY}; font-weight: 500;
}}
#SubSegmented QPushButton#SegmentButton:hover:!checked {{
    color: {t.TEXT}; background: rgba(255, 255, 255, 0.05);
}}
#SubSegmented QPushButton#SegmentButton:checked {{
    background: rgba(255, 255, 255, 0.11);
    border: 1px solid rgba(255, 255, 255, 0.14);
    color: {t.TEXT}; font-weight: 600;
}}
#SettingsFooter {{
    background: rgba(0, 0, 0, 0.18);
    border-top: 1px solid rgba(255, 255, 255, 0.07);
}}
#SettingsDialog QComboBox, #SettingsDialog QSpinBox, #SettingsDialog QDoubleSpinBox, #SettingsDialog QLineEdit {{
    background: rgba(255, 255, 255, 0.07);
    border: 1px solid rgba(255, 255, 255, 0.10);
    border-radius: 7px;
}}
#SettingsDialog QComboBox:hover, #SettingsDialog QSpinBox:hover, #SettingsDialog QDoubleSpinBox:hover, #SettingsDialog QLineEdit:hover {{
    background: rgba(255, 255, 255, 0.11);
    border-color: rgba(255, 255, 255, 0.16);
}}
#SettingsDialog QComboBox:focus, #SettingsDialog QSpinBox:focus, #SettingsDialog QDoubleSpinBox:focus, #SettingsDialog QLineEdit:focus {{
    border-color: {t.ACCENT};
    background: rgba(255, 255, 255, 0.10);
}}
#Card QPushButton, #SettingsFooter QPushButton {{
    background: rgba(255, 255, 255, 0.08);
    border: 1px solid rgba(255, 255, 255, 0.10);
}}
#Card QPushButton:hover, #SettingsFooter QPushButton:hover {{
    background: rgba(255, 255, 255, 0.13);
    border-color: rgba(255, 255, 255, 0.16);
}}
#Card QPushButton:pressed, #SettingsFooter QPushButton:pressed {{
    background: rgba(255, 255, 255, 0.18);
}}
#Card QPushButton:disabled, #SettingsFooter QPushButton:disabled {{
    background: rgba(255, 255, 255, 0.03);
    border-color: rgba(255, 255, 255, 0.05);
    color: {t.TERTIARY};
}}
#Card QPushButton[primary="true"], #SettingsFooter QPushButton[primary="true"] {{
    background: {t.ACCENT}; border: 1px solid {_rgba(t.ACCENT_HI, 0.65)}; color: #ffffff; font-weight: 600;
}}
#Card QPushButton[primary="true"]:hover, #SettingsFooter QPushButton[primary="true"]:hover {{
    background: {t.ACCENT_HI};
}}
#Card QPushButton[primary="true"]:disabled, #SettingsFooter QPushButton[primary="true"]:disabled {{
    background: #1c3a5c; border-color: transparent; color: #7f9bbb;
}}
#Card QPushButton[flat="true"] {{
    background: transparent; border: none; color: {t.ACCENT}; padding: 6px 8px;
}}
#Card QPushButton[flat="true"]:hover {{ background: {_rgba(t.ACCENT, 0.16)}; }}
QPushButton#CompactBtn {{ padding: 4px 6px; }}
QLabel#BgThumb {{
    background: rgba(0, 0, 0, 0.35);
    border: 1px solid rgba(255, 255, 255, 0.09);
    border-radius: 5px;
    color: {t.SECONDARY};
}}
QPushButton#KeyChip, #Card QPushButton#KeyChip {{
    background: rgba(255, 255, 255, 0.08);
    border: 1px solid rgba(255, 255, 255, 0.16);
    border-radius: 6px;
    padding: 3px 10px; min-height: 16px; min-width: 28px; font-weight: 600;
}}
QPushButton#KeyChip:hover, #Card QPushButton#KeyChip:hover {{
    border-color: {t.ACCENT}; background: rgba(255, 255, 255, 0.12);
}}
QPushButton#KeyChip[state="add"], #Card QPushButton#KeyChip[state="add"] {{
    background: transparent; border: 1px dashed rgba(255, 255, 255, 0.20); color: {t.TERTIARY}; font-weight: 400;
}}
QPushButton#KeyChip[state="capture"], #Card QPushButton#KeyChip[state="capture"] {{
    background: {t.ACCENT}; border-color: {t.ACCENT}; color: #ffffff;
}}
#Card QLabel#RowLabel {{ color: {t.TEXT}; }}
#Card QLabel#CacheTitle {{ color: {t.TEXT}; font-size: 16px; font-weight: 600; }}
#Card QLabel#CacheLabel {{ color: {t.TEXT}; font-size: 13px; font-weight: 600; }}
#Card QLabel#CacheSize {{ color: {_rgba(t.TEXT, 0.88)}; }}
#Card QPushButton#CacheOptions {{ padding: 2px 6px 8px; font-size: 16px; font-weight: 600; }}
#SettingsDialog QLabel#Credit {{ color: {t.TERTIARY}; font-size: 11px; }}
#SettingsDialog QLabel#ExportSummary {{ color: {t.TEXT}; font-weight: 600; }}
#SettingsDialog QLabel#ExportWarning {{ color: {t.LOOP}; font-size: 11px; }}
#SettingsDialog QLabel#ExportWarning[bad="true"] {{ color: {t.DANGER}; }}
#SettingsDialog QLabel#RowHint[bad="true"] {{ color: {t.DANGER}; }}
#SettingsDialog QLabel#RowLabel {{ color: {t.TEXT}; }}
#SettingsDialog QLabel#InfoValue {{ color: {t.TEXT}; font-size: 12px; }}
QFrame#ExportTabStrip QPushButton {{
    background: transparent; border: none; padding: 0; min-height: 0;
    color: {t.SECONDARY}; font-size: 13px; font-weight: 600;
}}
QFrame#ExportTabStrip QPushButton:hover {{ color: #ceced3; }}
QFrame#ExportTabStrip QPushButton:checked {{ color: {t.TEXT}; }}
QPushButton#LockAspectBtn {{
    background: rgba(255, 255, 255, 0.045); border: 1px solid rgba(255, 255, 255, 0.11);
    border-radius: 7px; padding: 0; min-height: 0;
}}
QPushButton#LockAspectBtn:hover {{
    background: rgba(255, 255, 255, 0.09); border-color: rgba(255, 255, 255, 0.22);
}}
QPushButton#LockAspectBtn:checked {{
    background: {_rgba(t.ACCENT, 0.22)}; border-color: {_rgba(t.ACCENT, 0.58)};
}}
QListWidget#JoinList {{ background: {t.SURFACE}; border: none; border-radius: 10px; padding: 4px; }}
QListWidget#JoinList::item {{ border-radius: 8px; }}
QListWidget#JoinList::item:selected {{ background: {t.ELEVATED}; }}
QWidget#JoinRow {{
    background: rgba(255, 255, 255, 0.03); border: 1px solid rgba(255, 255, 255, 0.07);
    border-radius: 8px;
}}
QWidget#JoinRow:hover {{ background: rgba(255, 255, 255, 0.055); border-color: rgba(255, 255, 255, 0.12); }}
QWidget#JoinRow QPushButton {{
    background: rgba(255, 255, 255, 0.065); border: 1px solid rgba(255, 255, 255, 0.10);
    border-radius: 6px; padding: 0 12px; min-height: 24px; max-height: 24px;
}}
QWidget#JoinRow QPushButton:hover {{ background: rgba(255, 255, 255, 0.115); border-color: rgba(255, 255, 255, 0.20); }}
QLabel#JoinThumb {{ background: #000000; border-radius: 5px; }}
QToolButton#JoinRemove {{
    background: transparent; color: {t.SECONDARY}; border: none; border-radius: 6px;
    padding: 0; min-width: 24px; max-width: 24px; min-height: 24px; max-height: 24px;
}}
QToolButton#JoinRemove:hover {{ background: {_rgba(t.DANGER, 0.18)}; color: {t.DANGER}; }}
#Card QLabel#RowHint, #SettingsDialog QLabel#RowHint, #PictureDialog QLabel#RowHint {{ color: {t.SECONDARY}; font-size: 11px; }}
QLabel#AudioSeekTip {{
    background: rgba(14, 14, 18, 222);
    color: #ffffff;
    border: 1px solid rgba(255, 255, 255, 28);
    border-radius: 6px;
    padding: 1px 4px;
}}

QDialog#PictureDialog {{
    background: {t.SURFACE};
    color: {t.TEXT};
    border: 1px solid rgba(255, 255, 255, 18);
}}
QDialog#PictureDialog QLabel {{ color: {t.TEXT}; background: transparent; }}
QDialog#PictureDialog QLabel#PictureSection {{
    color: {t.TERTIARY}; font-size: 10.5px; font-weight: 600; letter-spacing: 0.4px;
}}
QDialog#PictureDialog QLabel#PictureBadge {{
    color: {t.SECONDARY}; font-size: 11px; font-weight: 600;
    background: rgba(255, 255, 255, 10); border: 1px solid rgba(255, 255, 255, 16);
    border-radius: 9px; padding: 2px 8px;
}}
QDialog#PictureDialog QLabel#PictureBadge[modified="true"] {{
    color: {t.ACCENT_HI};
    background: {_rgba(t.ACCENT, 0.22)};
    border: 1px solid {_rgba(t.ACCENT, 0.48)};
}}
QDialog#PictureDialog QLabel#PictureStateLbl {{
    color: {t.TERTIARY}; font-size: 11.5px; font-weight: 500;
}}
QDialog#PictureDialog QLabel#PictureStateLbl[active="true"] {{
    color: {t.ACCENT_HI}; font-weight: 600;
}}
QDialog#PictureDialog QFrame#PictureCard {{
    background: rgba(255, 255, 255, 9);
    border: 1px solid rgba(255, 255, 255, 15);
    border-radius: 10px;
}}
QDialog#PictureDialog QPushButton#PictureChip {{
    background: rgba(255, 255, 255, 10);
    color: {t.SECONDARY};
    border: 1px solid rgba(255, 255, 255, 14);
    border-radius: 7px;
    padding: 4px 6px;
    font-size: 11.5px;
    font-weight: 500;
    min-height: 20px;
}}
QDialog#PictureDialog QPushButton#PictureChip:hover:!checked {{
    background: rgba(255, 255, 255, 20);
    color: {t.TEXT};
}}
QDialog#PictureDialog QPushButton#PictureChip:checked {{
    background: {_rgba(t.ACCENT, 0.34)};
    border-color: {_rgba(t.ACCENT, 0.65)};
    color: #ffffff;
    font-weight: 600;
}}
QDialog#PictureDialog QPushButton#PictureValueBtn {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    color: {t.TERTIARY};
    font-size: 11.5px;
    font-weight: 500;
    padding: 2px 4px;
    min-height: 20px;
    text-align: right;
}}
QDialog#PictureDialog QPushButton#PictureValueBtn[modified="true"] {{
    color: {t.ACCENT_HI};
    font-weight: 600;
}}
QDialog#PictureDialog QPushButton#PictureValueBtn[modified="true"]:hover {{
    background: rgba(255, 255, 255, 14);
    border-color: rgba(255, 255, 255, 18);
}}
QDialog#PictureDialog QPushButton#PictureActionBtn {{
    background: rgba(255, 255, 255, 14);
    color: {t.TEXT};
    border: 1px solid rgba(255, 255, 255, 18);
    border-radius: 7px;
    padding: 5px 14px;
    font-size: 12px;
    font-weight: 500;
    min-height: 20px;
}}
QDialog#PictureDialog QPushButton#PictureActionBtn:hover {{
    background: rgba(255, 255, 255, 24);
}}
QDialog#PictureDialog QPushButton#PictureActionBtn:disabled {{
    color: {t.TERTIARY};
    background: rgba(255, 255, 255, 6);
    border-color: rgba(255, 255, 255, 10);
}}
#Card QFrame#RowSep {{ background: rgba(255, 255, 255, 0.07); max-height: 1px; min-height: 1px; border: none; }}
QLabel#AccentDot {{ background: {t.ACCENT}; border-radius: 3px; }}
QToolButton#Swatch {{ border: 2px solid transparent; border-radius: 11px; padding: 0; }}
QToolButton#Swatch:hover {{ border-color: rgba(255,255,255,0.35); }}
QToolButton#Swatch:checked {{ border-color: #ffffff; }}

/* ---------- уведомление об обновлении ---------- */
QFrame#UpdateToastCard {{
    background: {rgba(t.PANEL, 0.94)};
    border: 1px solid rgba(255, 255, 255, 0.14);
    border-radius: 14px;
}}
QLabel#UpdateToastTitle {{ color: {t.TEXT}; font-size: 13px; font-weight: 600; background: transparent; }}
QLabel#UpdateToastSub {{ color: {t.SECONDARY}; font-size: 11.5px; background: transparent; }}
QToolButton#UpdateToastClose {{
    color: {t.SECONDARY}; background: transparent; border: none; padding: 2px 4px; font-size: 11px;
}}
QToolButton#UpdateToastClose:hover {{ color: {t.TEXT}; }}

/* ---------- домашний экран и Silven Hub ---------- */
#Placeholder QLabel#KeysHint {{ color: {t.TERTIARY}; font-size: 11px; }}
QLabel#RecentItemName {{ color: {t.TEXT}; }}
QLabel#RecentItemFolder {{ color: {t.SECONDARY}; font-size: 11px; }}
#SilvenHub QLabel#Title {{ color: {t.TEXT}; font-size: 28px; font-weight: 700; background: transparent; }}
#SilvenHub QLabel#Hint {{ color: {t.SECONDARY}; font-size: 13px; background: transparent; }}
#SilvenHub QFrame#HubDock {{
    background: rgba(24, 26, 36, 200);
    border: 1px solid rgba(255, 255, 255, 26);
    border-radius: 20px;
}}
#SilvenHub QLabel#RecentHeader {{
    color: {t.SECONDARY}; font-size: 11px; font-weight: 600; letter-spacing: 0.6px; background: transparent;
}}
#SilvenHub QToolButton#HubOpenBtn {{
    color: {t.SECONDARY}; background: rgba(255, 255, 255, 10);
    border: 1px solid rgba(255, 255, 255, 18); border-radius: 6px; padding: 0;
}}
#SilvenHub QToolButton#HubOpenBtn:hover {{
    color: {t.TEXT}; background: rgba(255, 255, 255, 22); border-color: {t.ACCENT};
}}
#SilvenHub QPushButton#RecentChip {{
    background: rgba(24, 26, 36, 185);
    border: 1px solid rgba(255, 255, 255, 22); border-radius: 10px;
    padding: 0 12px; color: {t.TEXT}; font-size: 12px; text-align: left;
}}
#SilvenHub QPushButton#RecentChip:hover {{
    background: rgba(255, 255, 255, 24); border-color: {t.ACCENT};
}}
#SilvenHub QLabel#KeysHint {{ color: {t.TERTIARY}; font-size: 11px; background: transparent; }}

/* ---------- очередь видео ---------- */
QFrame#QueueCard {{
    background: {t.SURFACE}; border: 1px solid rgba(255, 255, 255, 20); border-radius: 12px;
}}
QListWidget#QueueList {{ background: transparent; border: none; outline: none; padding: 0px; }}
QLabel#QueueStatusLabel {{ color: {t.TEXT}; font-weight: 600; }}
QLabel#QueueSectionTitle {{ color: {t.TEXT}; font-weight: 600; font-size: 13px; }}
QFrame#QueueSep {{ background: rgba(255, 255, 255, 16); border: none; }}
QLabel#QueueStatusDot {{ background: {t.TERTIARY}; border-radius: 4px; }}
QLabel#QueueStatusDot[active="true"] {{ background: {t.ACCENT}; }}

/* ---------- склейка и статус ассоциаций ---------- */
QLabel#JoinLength {{ padding-right: 4px; }}
#SettingsDialog QLabel#DefaultStatus {{ color: {t.SECONDARY}; }}
#SettingsDialog QLabel#DefaultStatus[registered="true"] {{ color: {t.SUCCESS}; }}

/* ---------- аудиоплеер, очередь и сохранённые плейлисты ---------- */
QDialog#AudioDarkDialog {{ background: {t.SURFACE}; color: {t.TEXT}; }}
QDialog#AudioDarkDialog QLabel {{ color: {t.TEXT}; background: transparent; }}
QDialog#AudioDarkDialog QLabel#AudioDialogTitle {{ font-size: 13px; font-weight: 600; color: {t.TEXT}; }}
QDialog#AudioDarkDialog QLabel#AudioDialogBody {{ font-size: 12px; color: {t.SECONDARY}; }}
QDialog#AudioDarkDialog QLineEdit {{
    background: rgba(255, 255, 255, 16); border: 1px solid rgba(255, 255, 255, 28);
    border-radius: 8px; padding: 7px 10px; color: {t.TEXT}; font-size: 12.5px;
}}
QDialog#AudioDarkDialog QLineEdit:focus {{ border-color: {t.ACCENT}; background: rgba(255, 255, 255, 22); }}
QDialog#AudioDarkDialog QPushButton {{
    background: rgba(255, 255, 255, 16); border: 1px solid rgba(255, 255, 255, 22);
    border-radius: 8px; padding: 6px 14px; color: {t.TEXT}; font-size: 12px; font-weight: 600;
}}
QDialog#AudioDarkDialog QPushButton:hover {{ background: rgba(255, 255, 255, 26); }}
QDialog#AudioDarkDialog QPushButton[role="primary"] {{ background: {t.ACCENT}; border-color: {t.ACCENT_HI}; color: #ffffff; }}
QDialog#AudioDarkDialog QPushButton[role="primary"]:hover {{ background: {t.ACCENT_HI}; }}
QDialog#AudioDarkDialog QPushButton[role="primary"]:disabled {{
    background: rgba(255, 255, 255, 14); border-color: rgba(255, 255, 255, 12); color: {t.TERTIARY};
}}
QDialog#AudioDarkDialog QPushButton[role="danger"] {{ background: {t.DANGER}; border-color: {t.DANGER}; color: #ffffff; }}
QDialog#AudioDarkDialog QPushButton[role="danger"]:hover {{ background: {danger_hi}; }}

QFrame#AudioSidebarTabs QPushButton {{
    background: transparent; border: none; padding: 0; min-height: 0;
    color: {t.SECONDARY}; font-size: 13px; font-weight: 600;
}}
QFrame#AudioSidebarTabs QPushButton:hover {{ color: #ceced3; }}
QFrame#AudioSidebarTabs QPushButton:checked {{ color: {t.TEXT}; }}

#AudioQueueSidebar {{ background: transparent; border: none; }}
#AudioQueueSidebar QLineEdit {{
    background: rgba(255, 255, 255, 14);
    border: 1px solid rgba(255, 255, 255, 22);
    border-radius: 8px;
    padding: 6px 10px;
    color: {t.TEXT};
    font-size: 12px;
}}
#AudioQueueSidebar QLineEdit:focus {{ border-color: {t.ACCENT}; background: rgba(255, 255, 255, 22); }}
#AudioQueueSidebar QListWidget {{ background: transparent; border: none; outline: none; color: {t.TEXT}; }}
#AudioQueueSidebar QScrollBar:vertical {{ width: 10px; background: transparent; border: none; margin: 0px; }}
QScrollBar#AudioOverlayScrollBar:vertical {{ background: transparent; border: none; margin: 0px; }}
QLabel#AudioQueueHeader, QLabel#AudioPaneTitle {{ color: {t.SECONDARY}; font-size: 12px; font-weight: 600; }}
QLabel#AudioDetailTitle {{ color: {t.TEXT}; font-size: 12px; font-weight: 600; }}
QLabel#AudioEmptyTitle {{ color: {t.SECONDARY}; font-size: 12.5px; font-weight: 600; }}
QLabel#AudioEmptyHint {{ color: {t.TERTIARY}; font-size: 11px; }}
QPushButton#AudioEmptyPrimaryBtn {{
    background: {t.ACCENT}; border: none; border-radius: 8px;
    padding: 7px 14px; color: #ffffff; font-size: 12px; font-weight: 600;
}}
QPushButton#AudioEmptyPrimaryBtn:hover {{ background: {t.ACCENT_HI}; }}
QPushButton#AudioEmptySecondaryBtn {{
    background: rgba(255, 255, 255, 16); border: 1px solid rgba(255, 255, 255, 22);
    border-radius: 8px; padding: 6px 12px; color: {t.TEXT}; font-size: 11.5px; font-weight: 600;
}}
QPushButton#AudioEmptySecondaryBtn:hover {{ background: rgba(255, 255, 255, 24); }}

QToolButton#AudioPlayBtn {{ padding: 0; border: none; background: transparent; color: {t.TEXT}; }}
QToolButton#AudioToolBtn {{ background: transparent; border: none; color: {t.TEXT}; }}
QToolButton#AudioToolBtn[btnSize="38"] {{ border-radius: 19px; }}
QToolButton#AudioToolBtn[btnSize="32"] {{ border-radius: 16px; }}
QToolButton#AudioToolBtn[btnSize="28"] {{ border-radius: 14px; }}
QToolButton#AudioToolBtn:hover {{ background: rgba(255, 255, 255, 28); }}
QToolButton#AudioToolBtn:pressed {{ background: rgba(255, 255, 255, 45); }}
QToolButton#AudioToolBtn:disabled {{ color: {t.TERTIARY}; }}
QSplitter#AudioSplitter {{ background: transparent; }}
QSplitter#AudioSplitter::handle:horizontal {{
    background: qlineargradient(x1: 0, y1: 0, x2: 1, y2: 0,
    stop: 0.0 transparent, stop: 0.49 transparent,
    stop: 0.50 rgba(255, 255, 255, 22), stop: 0.67 rgba(255, 255, 255, 22),
    stop: 0.68 transparent, stop: 1.0 transparent);
}}
QSplitter#AudioSplitter::handle:horizontal:hover:!disabled {{
    background: qlineargradient(x1: 0, y1: 0, x2: 1, y2: 0,
    stop: 0.0 transparent, stop: 0.32 transparent,
    stop: 0.36 {_rgba(t.ACCENT, 0.85)}, stop: 0.82 {_rgba(t.ACCENT, 0.85)},
    stop: 0.86 transparent, stop: 1.0 transparent);
}}
QToolButton#AudioUndoNotice {{
    background: {t.ELEVATED}; color: {t.TEXT}; border: 1px solid {_rgba(t.ACCENT, 0.45)};
    padding: 8px; border-radius: 8px;
}}
QToolButton#AudioUndoNotice:hover {{ background: {_rgba(t.ACCENT, 0.32)}; border-color: {t.ACCENT}; color: #ffffff; }}
QLabel#AudioTechLabel {{ color: {t.TERTIARY}; font-size: 10.5px; }}
QLabel#AudioArtistLabel {{ color: {t.SECONDARY}; font-size: 12px; }}
QLabel#AudioTimeLabel {{ color: {t.SECONDARY}; }}

QFrame#MiniSep {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
    stop:0 rgba(255,255,255,0), stop:0.22 rgba(255,255,255,38),
    stop:0.78 rgba(255,255,255,38), stop:1 rgba(255,255,255,0));
    border: none;
}}
QToolButton#AudioMiniIconBtn {{ background: transparent; border: none; color: {t.TEXT}; }}
QToolButton#AudioMiniIconBtn[btnSize="26"] {{ border-radius: 13px; }}
QToolButton#AudioMiniIconBtn[btnSize="24"] {{ border-radius: 12px; }}
QToolButton#AudioMiniIconBtn:hover {{ background: rgba(255, 255, 255, 28); }}
QToolButton#AudioMiniIconBtn:pressed {{ background: rgba(255, 255, 255, 45); }}
QToolButton#AudioMiniIconBtn:disabled {{ color: {t.TERTIARY}; }}
QToolButton#AudioMiniChromeBtn {{ background: transparent; border: none; border-radius: 5px; color: {t.SECONDARY}; }}
QToolButton#AudioMiniChromeBtn:hover {{ background: rgba(255, 255, 255, 26); color: {t.TEXT}; }}
QToolButton#AudioMiniChromeBtn[danger="true"]:hover {{ background: {t.DANGER}; color: #ffffff; }}
QToolButton#AudioMiniChromeBtn:pressed {{ background: rgba(255, 255, 255, 42); }}

/* ---------- редактор тегов аудио ---------- */
QLabel#TagCoverPreview {{
    background: {t.ELEVATED}; border: 1px solid {t.SEPARATOR};
    border-radius: 14px; color: {t.SECONDARY};
}}
QLabel#TagHint {{ color: {t.SECONDARY}; font-size: 11px; }}
QFrame#TagFormCard {{
    background: rgba(255, 255, 255, 0.03);
    border: 1px solid {t.SEPARATOR};
    border-radius: 12px;
}}
QLabel#TagFieldLabel {{ color: {t.SECONDARY}; font-size: 12px; background: transparent; }}
QFrame#TagDivider {{ background: {t.SEPARATOR}; border: none; }}

/* ---------- фоторедактор и стартовый экран фото ---------- */
#TextActions {{
    background: {_rgba(t.PANEL, 0.85)};
    border-radius: 10px;
    border: 1px solid rgba(255, 255, 255, 0.14);
}}
#TextActions QToolButton {{ background: transparent; border: none; border-radius: 6px; }}
#TextActions QToolButton:hover {{ background: rgba(255, 255, 255, 0.14); }}
#TextActions QToolButton#apply {{ background: {_rgba(t.ACCENT, 0.85)}; color: #ffffff; }}
#TextActions QToolButton#apply:hover {{ background: {t.ACCENT_HI}; color: #ffffff; }}
#Placeholder QPushButton#PhotoRecentItem {{
    text-align: left; padding: 7px 12px; color: {t.TEXT};
    background: transparent; border: none; border-radius: 7px;
}}
#Placeholder QPushButton#PhotoRecentItem:hover {{ background: rgba(255, 255, 255, 20); }}
QSpinBox#PhotoPopupSpin {{
    background: rgba(255, 255, 255, 0.10); color: {t.TEXT};
    border: 1px solid rgba(255, 255, 255, 0.16); border-radius: 6px; padding: 3px 6px;
}}
QLabel#PhotoRecentLabel {{ color: {t.SECONDARY}; font-size: 10px; }}
#PhotoEditBar QToolButton#PhotoOpacityBadge {{ font-size: 11px; padding: 2px 4px; color: {t.SECONDARY}; }}
#PhotoEditBar QSpinBox#PhotoFontSizeSpin {{
    background: rgba(255, 255, 255, 0.08); color: {t.TEXT};
    border: 0; border-radius: 6px; padding: 3px 4px; min-height: 0;
}}
QTextEdit#PhotoTextEditor {{ background: transparent; border: none; }}

/* ---------- шапка окон (TitleBarContent) ---------- */
#TitleBarContent QToolButton#TitleBarBtn {{
    background: transparent; border: none; border-radius: 0; color: {t.SECONDARY};
}}
#TitleBarContent QToolButton#TitleBarBtn:hover {{ background: rgba(255, 255, 255, 22); color: {t.TEXT}; }}
#TitleBarContent QToolButton#TitleBarBtn:pressed {{ background: rgba(255, 255, 255, 42); }}
#TitleBarContent QToolButton#TitleBarBtn[tbFloating="true"],
#TitleBarContent QToolButton#TitleBarBtn[tbActionsOnly="true"] {{ border-radius: 5px; }}
#TitleBarContent QToolButton#TitleBarBtn[tbHighlighted="true"] {{ color: #ffffff; }}
#TitleBarContent QToolButton#TitleBarBtn[tbHighlighted="true"]:hover {{ background: rgba(255, 255, 255, 22); color: #ffffff; }}
#TitleBarContent QToolButton#TitleBarBtn[tbActionsOnly="true"] {{ color: {t.TEXT}; padding: 0; min-width: 0; }}
#TitleBarContent QToolButton#TitleBarBtn[tbActionsOnly="true"]:hover {{ background: rgba(255, 255, 255, 22); color: {t.TEXT}; }}
#TitleBarContent QToolButton#TitleBarBtn[tbActionsOnly="true"]:disabled {{ color: rgba(255, 255, 255, 75); }}
#TitleBarContent QToolButton#TitleBarBtn[tbAccent="true"]:checked {{ color: {t.ACCENT}; }}
#TitleBarContent QToolButton#TitleBarBtn[tbAccent="true"]:checked:hover {{
    background: rgba(255, 255, 255, 22); color: {t.ACCENT_HI};
}}
#TitleBarContent QToolButton#TitleBarBtn[tbActionsOnly="true"][tbAccent="true"]:checked {{
    background: {_rgba(t.ACCENT, 0.22)}; color: {t.ACCENT_HI};
}}
#TitleBarContent QToolButton#TitleBarBtn[tbActionsOnly="true"][tbAccent="true"]:checked:hover {{
    background: rgba(255, 255, 255, 22); color: {t.ACCENT_HI};
}}
#TitleBarContent QToolButton#TitleBarBtn[tbDanger="true"]:hover {{ background: {t.DANGER}; color: #ffffff; }}
"""
