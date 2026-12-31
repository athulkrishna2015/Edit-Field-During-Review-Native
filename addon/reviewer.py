# -*- coding: utf-8 -*-

import inspect
import json
import re
from typing import Any, Dict, Optional, Tuple

import anki
import anki.template
import aqt
from anki.cards import Card
from anki.notes import Note
from anki.template import TemplateRenderContext
from anki.utils import to_json_bytes
from aqt import gui_hooks, mw
from aqt.editor import Editor
from aqt.qt import *
from aqt.reviewer import Reviewer, ReviewerBottomBar
from aqt.utils import tooltip

from . import config as cfg
from . import utils
from .editor import EmbeddedReviewerEditor
from .log_handler import logger

_BLOCK_TAG_RE = re.compile(
    r"<(?:table|thead|tbody|tfoot|tr|th|td|ul|ol|li|p|div|h[1-6]|blockquote|pre|hr|section|article|figure|dl|details)\b",
    re.IGNORECASE,
)
_AI_HINTS_BLOCK_RE = re.compile(
    r'<div[^>]*class=["\'][^"\']*\bai-hints-json\b[^"\']*["\'][^>]*>.*?</div>',
    re.DOTALL | re.IGNORECASE,
)
_ALREADY_WRAPPED_RE = re.compile(
    r"^\s*<(?:span|div)\s+data-efdrc-idx=",
    re.IGNORECASE,
)


def _is_missing_card_error(exc: BaseException) -> bool:
    """Recognize Anki's missing-card errors across backend versions."""
    return "NotFoundError" in type(exc).__name__ or "No such card" in str(exc)


class EFDRC:
    def __init__(self) -> None:
        self.addon_name = mw.addonManager.addonFromModule(__name__)
        self.editor: Optional[Editor] = None
        self.editor_widget: Optional[QWidget] = None
        self.editor_container: Optional[QWidget] = None

        self.done_btn: Optional[QPushButton] = None
        self.done_shortcut: Optional[QShortcut] = None
        self.done_shortcut_numpad: Optional[QShortcut] = None
        self.cancel_shortcut: Optional[QShortcut] = None
        self.undo_shortcut: Optional[QShortcut] = None
        self.redo_shortcut: Optional[QShortcut] = None
        self.redo_alt_shortcut: Optional[QShortcut] = None
        self.saved_main_undo_shortcuts: Optional[list[QKeySequence]] = None
        self.saved_main_redo_shortcuts: Optional[list[QKeySequence]] = None
        self.main_editor_pref_snapshot: Optional[Dict[str, Any]] = None
        self.note_snapshot: Optional[Dict[str, str]] = None
        self.active_card_id: Optional[int] = None
        self.is_saving = False
        self.reload_after_save = False
        self.pending_refocus_field_idx: Optional[int] = None
        self.pending_refocus_force = False
        self.preload_delay_ms = 150
        self.preload_timer = QTimer(mw)
        self.preload_timer.setSingleShot(True)
        qconnect(self.preload_timer.timeout, self._run_deferred_preload)
        self.add_window_preload_timer = QTimer(mw)
        self.add_window_preload_timer.setSingleShot(True)
        qconnect(self.add_window_preload_timer.timeout, self._preload_add_window)
        self.refocus_timer = QTimer(mw)
        self.refocus_timer.setSingleShot(True)
        qconnect(self.refocus_timer.timeout, self._restore_editor_focus)

        self.profile_is_closing = False
        self.add_window_last_deck_id = None
        self._last_synced_add_cards_deck_id = None
        self.load_config()
        self._filter_cache: Dict[str, bool] = {}

        gui_hooks.webview_did_receive_js_message.append(self.on_js_message)
        gui_hooks.reviewer_did_show_question.append(self.on_reviewer_rendered)
        gui_hooks.reviewer_did_show_answer.append(self.on_reviewer_rendered)
        gui_hooks.state_shortcuts_will_change.append(self.on_state_shortcuts_will_change)
        gui_hooks.state_did_change.append(self.on_state_did_change)
        gui_hooks.profile_will_close.append(self.on_profile_will_close)
        gui_hooks.profile_did_open.append(self.on_profile_did_open)
        gui_hooks.add_cards_did_init.append(self.on_add_cards_did_init)
        anki.hooks.field_filter.append(self.on_field_filter)
        gui_hooks.webview_will_set_content.append(self.on_webview_will_set_content)

        mw.addonManager.setConfigAction(self.addon_name, self.on_config_action)

        # Add to Tools menu
        action = QAction("EFDRN Configuration", mw)
        qconnect(action.triggered, self.on_config_action)
        mw.form.menuTools.addAction(action)

        # Patch dialog manager for preloading AddCards
        self._patch_dialogs_open()

        if getattr(mw, "state", None) == "review":
            self.schedule_editor_preload()
            self.schedule_add_window_preload(delay_ms=2000)

    def load_config(self) -> None:
        raw = mw.addonManager.getConfig(self.addon_name)
        config = cfg.default_config()
        if isinstance(raw, dict):
            config.update(raw)
            reviewer_prefs = cfg.default_editor_preferences()
            if isinstance(raw.get("reviewer_editor_preferences"), dict):
                reviewer_prefs.update(raw["reviewer_editor_preferences"])
            config["reviewer_editor_preferences"] = reviewer_prefs
        self.config = config

    def _should_separate_editor_preferences(self) -> bool:
        return bool(self.config.get("separate_editor_preferences", True))

    def _reviewer_editor_preferences(self) -> Dict[str, Any]:
        prefs = dict(cfg.default_editor_preferences())
        stored = self.config.get("reviewer_editor_preferences", {})
        if isinstance(stored, dict):
            prefs.update(stored)
        return prefs

    def _activate_reviewer_editor_preferences(self) -> None:
        if not self._should_separate_editor_preferences():
            return
        if self.main_editor_pref_snapshot is None:
            self.main_editor_pref_snapshot = cfg.collect_editor_preferences()
        cfg.apply_editor_preferences(self._reviewer_editor_preferences(), self.editor)

    def _deactivate_reviewer_editor_preferences(self) -> None:
        if self.main_editor_pref_snapshot is None:
            return

        if self._should_separate_editor_preferences():
            self.config["reviewer_editor_preferences"] = cfg.collect_editor_preferences()
            mw.addonManager.writeConfig(self.addon_name, self.config)

        snapshot = self.main_editor_pref_snapshot
        self.main_editor_pref_snapshot = None
        cfg.apply_editor_preferences(snapshot, self.editor)

    def _refresh_editor_controls(self) -> None:
        if self.done_btn:
            try:
                self.done_btn.setText("Done (Ctrl+Enter)")
            except RuntimeError:
                pass

    def _apply_shortcut_config(self) -> None:
        self._refresh_editor_controls()

    def _sync_reviewer_js_config(self, card: Optional[Card] = None) -> None:
        if getattr(mw, "state", None) != "review":
            return
        reviewer = getattr(mw, "reviewer", None)
        web = getattr(reviewer, "web", None)
        if not web:
            return
        if card is None:
            card = getattr(reviewer, "card", None)
        is_io = False
        if card is not None:
            try:
                is_io = utils.note_is_image_occlusion(card.note())
            except Exception:
                is_io = False
        js_conf = {
            "modifier": self.config.get("trigger_modifier", "Ctrl"),
            "action": self.config.get("trigger_action", "Click"),
            "showOutline": bool(self.config.get("show_outline", False)),
            "isImageOcclusion": bool(is_io),
        }
        try:
            web.eval(
                f"if (window.EFDRC && typeof EFDRC.updateConfig === 'function') "
                f"{{ EFDRC.updateConfig({json.dumps(js_conf)}); }}"
            )
        except Exception:
            pass

    def on_config_action(self, initial_tab: int = 0) -> None:
        def on_save():
            self.load_config()
            self._filter_cache.clear()
            self._apply_shortcut_config()
            self._sync_reviewer_js_config()
            if not self.config.get("preload_add_window", False):
                self.cancel_add_window_preload()
                self._close_hidden_preloaded_add_cards()
            elif getattr(mw, "state", None) == "review":
                self.schedule_add_window_preload(delay_ms=2000)

        cfg.on_config_action(
            mw.addonManager, self.addon_name, on_save, initial_tab=initial_tab
        )

    def setup_ui(self) -> None:
        if self.editor_widget:
            try:
                self.editor_widget.isHidden()
                return
            except RuntimeError:
                self.editor_widget = None
                self.editor_container = None
                if self.editor:
                    try:
                        self.editor.cleanup()
                    except Exception:
                        pass
                    self.editor = None

        central = mw.centralWidget()
        if not central:
            return

        self.editor_widget = QWidget(central)
        self.editor_widget.setMinimumHeight(0)
        self.editor_widget.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        layout = QVBoxLayout(self.editor_widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        top_bar = QWidget()
        top_bar.setStyleSheet(
            "background: palette(window); border-bottom: 1px solid #888;"
        )
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(10, 5, 10, 5)
        top_layout.addWidget(QLabel("<b>Native Field Editor</b>"))
        top_layout.addStretch()

        self.done_btn = QPushButton("Done (Ctrl+Enter)")
        self.done_btn.clicked.connect(lambda _checked=False: self.hide_editor())
        top_layout.addWidget(self.done_btn)
        layout.addWidget(top_bar)

        # Anki's Editor expects to own the layout of the host widget.
        self.editor_container = QWidget()
        self.editor_container.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        layout.addWidget(self.editor_container, 1)

        cw_layout = central.layout()
        if cw_layout:
            insert_at = cw_layout.indexOf(mw.reviewer.web)
            if insert_at < 0:
                insert_at = cw_layout.count()
            cw_layout.insertWidget(insert_at, self.editor_widget, 1)

        self._install_shortcuts()
        self._refresh_editor_controls()
        self.editor_widget.hide()

    def _install_shortcuts(self) -> None:
        if self.done_shortcut:
            self._apply_shortcut_config()
            return

        self.done_shortcut = QShortcut(QKeySequence("Ctrl+Return"), mw)
        self.done_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        qconnect(self.done_shortcut.activated, self._on_done_shortcut)

        self.done_shortcut_numpad = QShortcut(QKeySequence("Ctrl+Enter"), mw)
        self.done_shortcut_numpad.setContext(Qt.ShortcutContext.WindowShortcut)
        qconnect(self.done_shortcut_numpad.activated, self._on_done_shortcut)

        self.cancel_shortcut = QShortcut(QKeySequence("Escape"), mw)
        self.cancel_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        qconnect(self.cancel_shortcut.activated, self._on_cancel_shortcut)

        self.undo_shortcut = QShortcut(QKeySequence.StandardKey.Undo, mw)
        self.undo_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        qconnect(self.undo_shortcut.activated, self._on_editor_undo)

        self.redo_shortcut = QShortcut(QKeySequence.StandardKey.Redo, mw)
        self.redo_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        qconnect(self.redo_shortcut.activated, self._on_editor_redo)

        self.redo_alt_shortcut = QShortcut(QKeySequence("Ctrl+Y"), mw)
        self.redo_alt_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        qconnect(self.redo_alt_shortcut.activated, self._on_editor_redo)

        self._apply_shortcut_config()
        self._set_shortcuts_enabled(False)

    def _set_shortcuts_enabled(self, enabled: bool) -> None:
        for shortcut in (
            self.done_shortcut,
            self.done_shortcut_numpad,
            self.cancel_shortcut,
            self.undo_shortcut,
            self.redo_shortcut,
            self.redo_alt_shortcut,
        ):
            if shortcut:
                try:
                    shortcut.setEnabled(enabled)
                except RuntimeError:
                    pass

    def _active_editor_field_idx(self) -> Optional[int]:
        if not self.editor:
            return None
        current_idx = getattr(self.editor, "currentField", None)
        if current_idx is not None:
            return current_idx
        return getattr(self.editor, "last_field_index", None)

    def schedule_editor_refocus(
        self,
        field_idx: Optional[int] = None,
        delay_ms: int = 75,
        force: bool = False,
    ) -> None:
        if field_idx is None:
            field_idx = self._active_editor_field_idx()
        self.pending_refocus_field_idx = field_idx
        self.pending_refocus_force = self.pending_refocus_force or force
        if self.refocus_timer.isActive():
            self.refocus_timer.stop()
        self.refocus_timer.start(delay_ms)

    def _restore_editor_focus(self) -> None:
        if (
            not self._editor_is_visible()
            or not self.editor
            or not getattr(self.editor, "web", None)
            or getattr(mw, "state", None) != "review"
        ):
            return

        field_idx = self.pending_refocus_field_idx
        force_refocus = self.pending_refocus_force
        if field_idx is None:
            field_idx = self._active_editor_field_idx()
        self.pending_refocus_field_idx = None
        self.pending_refocus_force = False
        if field_idx is None:
            if force_refocus:
                self.editor.web.setFocus()
            return

        if force_refocus:
            self.editor.web.setFocus()

        self.editor.web.eval(
            'require("anki/ui").loaded.then(() => {'
            f"const forceFocus = {json.dumps(force_refocus)};"
            f"const targetIndex = {int(field_idx)};"
            "const isEditable = (el) => !!el && ("
            "el.isContentEditable || el.tagName === 'TEXTAREA' || "
            "(el.tagName === 'INPUT' && !el.readOnly)"
            ");"
            "if (!forceFocus && isEditable(document.activeElement)) {"
            "  return;"
            "}"
            "if (typeof focusField === 'function') {"
            "  focusField(targetIndex);"
            "}"
            "});"
        )

    def _main_window_undo_actions(self) -> tuple[Optional[QAction], Optional[QAction]]:
        form = getattr(mw, "form", None)
        if not form:
            return (None, None)
        return (getattr(form, "actionUndo", None), getattr(form, "actionRedo", None))

    def _suspend_main_window_undo_shortcuts(self) -> None:
        undo_action, redo_action = self._main_window_undo_actions()
        if undo_action and self.saved_main_undo_shortcuts is None:
            self.saved_main_undo_shortcuts = list(undo_action.shortcuts())
            undo_action.setShortcuts([])
        if redo_action and self.saved_main_redo_shortcuts is None:
            self.saved_main_redo_shortcuts = list(redo_action.shortcuts())
            redo_action.setShortcuts([])

    def _restore_main_window_undo_shortcuts(self) -> None:
        undo_action, redo_action = self._main_window_undo_actions()
        if undo_action and self.saved_main_undo_shortcuts is not None:
            undo_action.setShortcuts(self.saved_main_undo_shortcuts)
            self.saved_main_undo_shortcuts = None
        if redo_action and self.saved_main_redo_shortcuts is not None:
            redo_action.setShortcuts(self.saved_main_redo_shortcuts)
            self.saved_main_redo_shortcuts = None

    def _on_done_shortcut(self) -> None:
        if self._editor_is_visible():
            self.hide_editor()

    def _on_cancel_shortcut(self) -> None:
        if self._editor_is_visible():
            self.hide_editor()

    def _run_editor_history_action(self, action: str) -> None:
        if (
            not self._editor_is_visible()
            or not self.editor
            or not getattr(self.editor, "web", None)
        ):
            return

        web = self.editor.web
        field_idx = self._active_editor_field_idx()

        web.setFocus()

        page_action = None
        if action == "undo":
            page_action = QWebEnginePage.WebAction.Undo
        elif action == "redo":
            page_action = QWebEnginePage.WebAction.Redo

        if page_action is not None:
            web.triggerPageAction(page_action)

        focus_js = "const fallbackIndex = null;"
        if field_idx is not None:
            focus_js = f"const fallbackIndex = {int(field_idx)};"

        web.eval(
            'require("anki/ui").loaded.then(() => {'
            "const isEditable = (el) => !!el && ("
            "el.isContentEditable || el.tagName === 'TEXTAREA' || "
            "(el.tagName === 'INPUT' && !el.readOnly)"
            ");"
            f"{focus_js}"
            "let active = document.activeElement;"
            "const hadEditableFocus = isEditable(active);"
            "if (!hadEditableFocus && fallbackIndex !== null) {"
            "  focusField(fallbackIndex);"
            "  active = document.activeElement;"
            "}"
            "if (!isEditable(active)) {"
            "  return;"
            "}"
            "if (typeof active.focus === 'function') {"
            "  active.focus();"
            "}"
            "if (!hadEditableFocus) {"
            f"  try {{ document.execCommand('{action}'); }} catch (_err) {{}}"
            "}"
            "try {"
            "  active.dispatchEvent(new InputEvent('input', { bubbles: true }));"
            "} catch (_err) {"
            "  active.dispatchEvent(new Event('input', { bubbles: true }));"
            "}"
            "});"
        )

    def _on_editor_undo(self) -> None:
        """Ctrl+Z handler. Behaviour depends on undo config.

        When ``enable_undo`` is on and style is not ``editor_only``,
        this delegates to the snapshot-revert logic. Otherwise it
        performs a normal in-editor undo.
        """
        if (
            self.config.get("enable_undo", False)
            and self.config.get("undo_style", "per_field") != "editor_only"
        ):
            self._on_card_restore_undo()
            return
        self._run_editor_history_action("undo")

    def _on_editor_redo(self) -> None:
        self._run_editor_history_action("redo")

    @staticmethod
    def _persist_note(note: Note) -> None:
        col = getattr(mw, "col", None)
        if col is not None and hasattr(col, "update_note"):
            col.update_note(note)
        elif hasattr(note, "flush"):
            note.flush()

    def _on_card_restore_undo(self) -> None:
        """Reset the note (or focused field) to the snapshot taken when the editor was opened.

        Behaviour depends on ``undo_style``:
        - ``full_snapshot``: reverts **all** fields to the snapshot.
        - ``per_field``: reverts only the **currently focused** field.
        - ``editor_only``: no-op (shortcut should already be disabled).
        """
        if not self._editor_is_visible() or not self.editor:
            return
        if self.note_snapshot is None:
            return

        undo_style = self.config.get("undo_style", "per_field")
        if undo_style == "editor_only":
            return

        def _do_restore() -> None:
            note = getattr(self.editor, "note", None)
            if note is None or self.note_snapshot is None:
                return

            field_idx = self._active_editor_field_idx()
            if field_idx is None:
                field_idx = 0
            changed = False

            if undo_style == "per_field":
                # Revert only the currently focused field
                field_name = self._field_name_for_index(note, field_idx)
                if (
                    field_name is not None
                    and field_name in self.note_snapshot
                    and note[field_name] != self.note_snapshot[field_name]
                ):
                    note[field_name] = self.note_snapshot[field_name]
                    changed = True
                if not changed:
                    tooltip("Nothing to revert in this field.")
                    return
                tooltip(f'Field "{field_name}" reverted.')
            else:
                # full_snapshot — revert all fields
                for field_name, original_value in self.note_snapshot.items():
                    if field_name in note and note[field_name] != original_value:
                        note[field_name] = original_value
                        changed = True
                if not changed:
                    tooltip("Nothing to revert.")
                    return
                tooltip("Changes reverted to the state from when editing started.")

            # Persist the reverted fields immediately so closing the editor without
            # further edits does not reload stale changes from the database.
            try:
                self._persist_note(note)
            except Exception as e:
                logger.error(f"Failed to persist reverted note: {e}")

            # Reload the editor to reflect the restored values
            card = mw.reviewer.card if mw.reviewer else None
            if card:
                self._set_editor_note(note, field_idx, card)
                self.schedule_editor_refocus(field_idx, delay_ms=120, force=True)

        # Flush current webview content -> Python note object, then restore.
        save_now = getattr(
            self.editor, "call_after_note_saved",
            getattr(self.editor, "saveNow", None),
        )
        if callable(save_now):
            try:
                save_now(_do_restore)
            except Exception as e:
                logger.error(f"Failed to flush editor before undo restore: {e}")
                _do_restore()
        else:
            _do_restore()

    @staticmethod
    def _field_name_for_index(note: Note, idx: int) -> Optional[str]:
        """Return the field name at *idx* for *note*, or ``None``."""
        try:
            fields = note.model()["flds"]
            if 0 <= idx < len(fields):
                return fields[idx]["name"]
        except Exception:
            pass
        return None

    def _editor_is_visible(self) -> bool:
        if not self.editor_widget:
            return False
        try:
            return not self.editor_widget.isHidden()
        except RuntimeError:
            self.editor_widget = None
            self.editor_container = None
            if self.editor:
                try:
                    self.editor.cleanup()
                except Exception:
                    pass
                self.editor = None
            return False

    def _set_review_screen_visible(self, visible: bool) -> None:
        web = getattr(mw, "web", None)
        if web:
            try:
                web.setVisible(visible)
            except RuntimeError:
                pass

    def _clear_editor_state(self) -> None:
        self.active_card_id = None
        self.note_snapshot = None
        self.reload_after_save = False
        self.pending_refocus_field_idx = None
        self.pending_refocus_force = False
        if self.refocus_timer.isActive():
            self.refocus_timer.stop()
        if self.done_btn:
            try:
                self.done_btn.setEnabled(True)
            except RuntimeError:
                pass

    def open_editor_for_current_card(self) -> bool:
        reviewer = getattr(mw, "reviewer", None)
        card = reviewer.card if reviewer and reviewer.card else None
        if not card:
            return False
        self.show_editor(utils.fallback_field_index_for_card(card, self.config))
        return True

    def open_image_occlusion_editor(self) -> bool:
        reviewer = getattr(mw, "reviewer", None)
        card = reviewer.card if reviewer and reviewer.card else None
        if not card:
            return False
        if not utils.note_is_image_occlusion(card.note()):
            return False
        if self._editor_is_visible():
            self.schedule_editor_refocus(delay_ms=30, force=True)
            return True
        if not utils.card_has_any_allowed_field(card, self.config):
            return False
        self.show_editor(utils.fallback_field_index_for_card(card, self.config))
        return True

    def _wrap(self, txt: str, field: str, ctx: TemplateRenderContext) -> str:
        try:
            txt = txt or ""
            if _ALREADY_WRAPPED_RE.match(txt):
                return txt
            flds = ctx.note().model()["flds"]
            idx = next((i for i, fld in enumerate(flds) if fld["name"] == field), None)
            if idx is None:
                # Field not in model (e.g. cloze:Text special syntax); don't wrap
                return txt

            # Add a class if the field is empty to help with selection
            # We ignore hidden AI-Hints blocks which might be present but visually empty
            check_txt = txt
            if "ai-hints-json" in check_txt.lower():
                check_txt = _AI_HINTS_BLOCK_RE.sub("", check_txt)

            stripped = check_txt.strip().lower()
            is_empty = not stripped or stripped in (
                "<br>",
                "<br/>",
                "<br />",
                "<div></div>",
                "<div><br></div>",
                "<div><br/></div>",
                "<div><br /></div>",
                "&nbsp;",
            )
            cls_attr = ' class="efdrc-empty"' if is_empty else ""
            # A span cannot legally contain block elements such as tables or
            # list items; browsers move those nodes outside the span, which
            # leaves the clickable outline incomplete. Use a block wrapper
            # for those fields so the whole rendered field stays together.
            wrapper = "div" if _BLOCK_TAG_RE.search(txt) else "span"
            return f'<{wrapper} data-efdrc-idx="{idx}"{cls_attr}>{txt}</{wrapper}>'
        except Exception:
            return txt or ""

    def on_field_filter(
        self, txt: str, field: str, filt: str, ctx: TemplateRenderContext
    ) -> str:
        card = None
        try:
            card = ctx.card()
        except Exception:
            card = None

        if filt == "edit":
            if card and not utils.field_allowed_for_card(card, field, self.config):
                return txt
            return self._wrap(txt, field, ctx)
        if filt:
            return txt

        # Unfiltered fields are only auto-wrapped when auto_enable is active
        # and rendering the active card in the reviewer (never in Browser/preview).
        if not self.config.get("auto_enable", True):
            return txt
        if getattr(ctx, "_browser", False) or getattr(mw, "state", None) != "review":
            return txt
        if not card:
            return txt
        reviewer = getattr(mw, "reviewer", None)
        current_card = reviewer.card if reviewer and reviewer.card else None
        if not current_card or current_card.id != card.id:
            return txt

        template_name = utils.template_name_for_card(card)

        cache_key = (
            f"{ctx.note().model()['id']}::{template_name}::{field}::_"
        )
        if cache_key in self._filter_cache:
            return self._wrap(txt, field, ctx) if self._filter_cache[cache_key] else txt

        if not utils.field_allowed_for_card(card, field, self.config):
            self._filter_cache[cache_key] = False
            return txt

        self._filter_cache[cache_key] = True
        return self._wrap(txt, field, ctx)

    def on_webview_will_set_content(
        self, web_content: aqt.webview.WebContent, context: Optional[Any]
    ) -> None:
        addon_package = mw.addonManager.addonFromModule(__name__)

        if isinstance(context, Reviewer):
            self._filter_cache.clear()
            web_content.js.append(f"/_addons/{addon_package}/web/efdrc.js")
            web_content.css.append(f"/_addons/{addon_package}/web/efdrc.css")
            reviewer = getattr(mw, "reviewer", None)
            card = reviewer.card if reviewer and reviewer.card else None
            is_io = False
            if card is not None:
                try:
                    is_io = utils.note_is_image_occlusion(card.note())
                except Exception:
                    is_io = False
            js_conf = {
                "modifier": self.config.get("trigger_modifier", "Ctrl"),
                "action": self.config.get("trigger_action", "Click"),
                "mode": "reviewer",
                "showOutline": bool(self.config.get("show_outline", False)),
                "isImageOcclusion": is_io,
            }
            web_content.body += f"<script>EFDRC.setup({json.dumps(js_conf)});</script>"
            return

        if isinstance(context, ReviewerBottomBar) and self.config.get(
            "show_review_button", False
        ):
            web_content.js.append(f"/_addons/{addon_package}/web/efdrc.js")
            js_conf = {"mode": "bottom"}
            web_content.body += f"<script>EFDRC.setup({json.dumps(js_conf)});</script>"

    def on_js_message(
        self, handled: Tuple[bool, Any], message: str, context: Any
    ) -> Tuple[bool, Any]:
        if message == "edit" and isinstance(context, Reviewer):
            if self.open_image_occlusion_editor():
                return (True, None)
        if message == "EFDRC!edit_native" and isinstance(
            context, (Reviewer, ReviewerBottomBar)
        ):
            if self._open_native_reviewer_editor():
                return (True, None)
        if message.startswith("EFDRC!edit#") and isinstance(context, Reviewer):
            try:
                self.show_editor(int(message.split("#", 1)[1]))
            except Exception as exc:
                tooltip(f"Error: {exc}")
            return (True, None)
        return handled

    def on_state_shortcuts_will_change(
        self, state: str, shortcuts: list[tuple[str, Any]]
    ) -> None:
        if state != "review":
            return
        replaced_e = replaced_kr = replaced_n = replaced_kr_native = False
        for i, (key, fn) in enumerate(shortcuts):
            if key == "e":
                shortcuts[i] = (key, self._on_review_edit_shortcut)
                replaced_e = True
            elif key == "ㄷ":
                shortcuts[i] = (key, self._on_review_edit_shortcut)
                replaced_kr = True
            elif key == "n":
                shortcuts[i] = (key, self._on_review_native_edit_shortcut)
                replaced_n = True
            elif key == "ㅜ":
                shortcuts[i] = (key, self._on_review_native_edit_shortcut)
                replaced_kr_native = True

        if not replaced_e:
            shortcuts.append(("e", self._on_review_edit_shortcut))
        if not replaced_kr:
            shortcuts.append(("ㄷ", self._on_review_edit_shortcut))
        if not replaced_n:
            shortcuts.append(("n", self._on_review_native_edit_shortcut))
        if not replaced_kr_native:
            shortcuts.append(("ㅜ", self._on_review_native_edit_shortcut))

    def _on_review_edit_shortcut(self) -> None:
        if self._editor_is_visible():
            self.schedule_editor_refocus(force=True)
            return
        if self.open_image_occlusion_editor():
            return
        mw.onEditCurrent()

    def _open_native_reviewer_editor(self) -> bool:
        if self._editor_is_visible():
            self.schedule_editor_refocus(force=True)
            return True
        if self.open_image_occlusion_editor():
            return True

        reviewer = getattr(mw, "reviewer", None)
        card = reviewer.card if reviewer and reviewer.card else None
        if not card:
            return False

        self.show_editor(utils.fallback_field_index_for_card(card, self.config))
        return True

    def _on_review_native_edit_shortcut(self) -> None:
        self._open_native_reviewer_editor()

    def on_state_did_change(self, new_state: str, old_state: str) -> None:
        if new_state == "review":
            self.schedule_editor_preload()
            self.schedule_add_window_preload(delay_ms=2000)
            return

        self.cancel_editor_preload()
        self.cancel_add_window_preload()
        if old_state == "review" or self._editor_is_visible() or self.is_saving:
            self.hide_editor(reload=False)

    def on_profile_will_close(self) -> None:
        self.profile_is_closing = True
        self.cancel_editor_preload()
        self.cancel_add_window_preload()
        self._filter_cache.clear()
        self._last_synced_add_cards_deck_id = None
        self.hide_editor(reload=False)
        self._deactivate_reviewer_editor_preferences()
        self._set_review_screen_visible(True)
        self._close_hidden_preloaded_add_cards()
        if self.editor:
            try:
                self.editor.cleanup()
            except Exception:
                pass
            self.editor = None
        if self.editor_widget:
            try:
                self.editor_widget.deleteLater()
            except RuntimeError:
                pass
            self.editor_widget = None
            self.editor_container = None

    def on_reviewer_rendered(self, card: Card) -> None:
        # Keep reviewer JS in sync for per-card flags (e.g. Image Occlusion).
        self._sync_reviewer_js_config(card)

        # Update AddCards deck if visible and the review card's deck changed
        try:
            add_cards = self._get_add_cards_dialog()
            if add_cards and add_cards.isVisible():
                reviewer = getattr(mw, "reviewer", None)
                current_card = getattr(reviewer, "card", None)
                if current_card and getattr(mw, "col", None) is not None:
                    deck_id = current_card.current_deck_id()
                    if deck_id != self._last_synced_add_cards_deck_id:
                        self._last_synced_add_cards_deck_id = deck_id
                        if hasattr(add_cards, "deck_chooser"):
                            if add_cards.deck_chooser.selected_deck_id != deck_id:
                                add_cards.deck_chooser.selected_deck_id = deck_id
                                deck_changed = getattr(
                                    add_cards.deck_chooser, "on_deck_changed", None
                                )
                                if callable(deck_changed):
                                    deck_changed(deck_id)
        except Exception as e:
            logger.error(f"Error updating AddCards deck to match reviewer: {e}")

        if not self._editor_is_visible():
            return

        reviewer = getattr(mw, "reviewer", None)
        current_card_id = reviewer.card.id if reviewer and reviewer.card else None
        if not current_card_id or current_card_id != self.active_card_id:
            self.hide_editor(reload=False)
            return

        # Reviewer redraws can happen while editing the same note; keep the
        # card hidden so the editor stays visually in control.
        self._set_review_screen_visible(False)
        self.schedule_editor_refocus()

    def should_defer_reviewer_refresh(self, reviewer: Reviewer, changes: Any) -> bool:
        if not self._editor_is_visible():
            return False
        if self.is_saving:
            return False
        current_card = getattr(reviewer, "card", None)
        current_card_id = current_card.id if current_card else None
        if not current_card_id or current_card_id != self.active_card_id:
            return False
        if getattr(changes, "study_queues", False):
            return False
        return bool(getattr(changes, "note_text", False))

    def should_auto_wrap_card(self, card: Card) -> bool:
        reviewer = getattr(mw, "reviewer", None)
        current_card = reviewer.card if reviewer and reviewer.card else None
        return bool(
            self.config.get("auto_enable", True)
            and getattr(mw, "state", None) == "review"
            and current_card
            and current_card.id == card.id
        )

    def editable_template_for_card(self, card: Card) -> Optional[dict]:
        if not self.should_auto_wrap_card(card):
            return None

        template = card.template()
        if not template:
            return None

        note = card.note()
        field_names = {field["name"] for field in note.model()["flds"]}
        updated = dict(template)
        changed = False
        for key in ("qfmt", "afmt", "bqfmt", "bafmt"):
            value = updated.get(key)
            if not isinstance(value, str) or not value:
                continue
            wrapped = utils.add_edit_filter_to_template(value, field_names)
            if wrapped != value:
                updated[key] = wrapped
                changed = True

        return updated if changed else None

    def _editor_uses_parent_window(self) -> bool:
        try:
            return "parentWindow" in inspect.signature(Editor.__init__).parameters
        except (TypeError, ValueError):
            return False

    def _create_editor(self, note: Note) -> Editor:
        assert self.editor_container is not None

        if self._editor_uses_parent_window():
            editor_mode = getattr(aqt.editor, "EditorMode", None)
            kwargs = {}
            if editor_mode is not None and hasattr(editor_mode, "EDIT_CURRENT"):
                kwargs["editor_mode"] = editor_mode.EDIT_CURRENT
            logger.debug("Creating EmbeddedReviewerEditor (parentWindow style)")
            return EmbeddedReviewerEditor(mw, self.editor_container, mw, **kwargs)

        logger.debug("Creating EmbeddedReviewerEditor (traditional style)")
        return EmbeddedReviewerEditor(mw, self.editor_container, note)

    def _ensure_editor_ready(self, note: Optional[Note] = None) -> None:
        self.setup_ui()
        if self.editor or not self.editor_container:
            return

        fallback_note = note or (mw.reviewer.card.note() if mw.reviewer.card else None)
        if fallback_note is None:
            return

        self.editor = self._create_editor(fallback_note)

    def cancel_editor_preload(self) -> None:
        if self.preload_timer.isActive():
            self.preload_timer.stop()

    def schedule_editor_preload(self) -> None:
        if getattr(mw, "state", None) != "review":
            return
        if self.editor or self._editor_is_visible() or self.is_saving:
            return
        if self.preload_timer.isActive():
            return
        self.preload_timer.start(self.preload_delay_ms)

    def _run_deferred_preload(self) -> None:
        if getattr(mw, "state", None) != "review":
            return
        if self.editor or self._editor_is_visible() or self.is_saving:
            return
        reviewer = getattr(mw, "reviewer", None)
        if not reviewer or not reviewer.card:
            return
        self.preload_editor()

    def preload_editor(self) -> None:
        if getattr(mw, "state", None) != "review":
            return

        self._activate_reviewer_editor_preferences()
        try:
            note = mw.reviewer.card.note() if mw.reviewer.card else None
            self._ensure_editor_ready(note)
        except Exception as e:
            logger.error(f"Failed to preload embedded editor: {e}")
        finally:
            if not self._editor_is_visible():
                self._deactivate_reviewer_editor_preferences()
        if self.editor_widget:
            try:
                self.editor_widget.hide()
            except RuntimeError:
                pass

    def _set_editor_note(self, note: Note, field_idx: int, card: Card) -> None:
        assert self.editor is not None

        self.editor.card = card

        set_note = getattr(self.editor, "set_note", getattr(self.editor, "setNote", None))
        if callable(set_note):
            try:
                set_note(note, focusTo=field_idx)
                return
            except TypeError:
                set_note(note)

        self.editor.loadNote(field_idx)

    def show_editor(self, field_idx: int) -> None:
        if self.is_saving:
            return
        if getattr(mw, "state", None) != "review":
            tooltip("Open the reviewer before editing fields.")
            return
        self.cancel_editor_preload()

        reviewer = getattr(mw, "reviewer", None)
        card = reviewer.card if reviewer and reviewer.card else None
        if not card:
            tooltip("No active card to edit.")
            return

        try:
            note = card.note()
        except Exception as e:
            if _is_missing_card_error(e):
                tooltip("Card no longer exists.")
                return
            raise

        field_count = len(getattr(note, "fields", []))
        if field_count == 0:
            tooltip("This note has no editable fields.")
            return
        if field_idx < 0 or field_idx >= field_count:
            field_idx = 0

        self._activate_reviewer_editor_preferences()
        try:
            self._ensure_editor_ready(note)
        except Exception as e:
            logger.error(f"Failed to initialize embedded editor: {e}")
            self._deactivate_reviewer_editor_preferences()
            tooltip("Editor could not be initialized.")
            return

        if not self.editor or not self.editor_widget:
            tooltip("Editor could not be initialized.")
            self._deactivate_reviewer_editor_preferences()
            return

        self.active_card_id = card.id
        self.reload_after_save = False
        # Capture a snapshot of all field values before editing begins so the
        # optional fallback shortcut can revert to this exact state.
        self.note_snapshot = {name: value for name, value in note.items()}
        self._suspend_main_window_undo_shortcuts()
        self._set_shortcuts_enabled(True)
        try:
            self.editor_widget.show()
        except RuntimeError:
            self._restore_main_window_undo_shortcuts()
            self._set_shortcuts_enabled(False)
            self._deactivate_reviewer_editor_preferences()
            self._clear_editor_state()
            return

        self._set_review_screen_visible(False)
        self._set_editor_note(note, field_idx, card)
        self.schedule_editor_refocus(field_idx, delay_ms=120, force=True)
        if self.done_btn:
            try:
                self.done_btn.setEnabled(True)
            except RuntimeError:
                pass

    def hide_editor(self, reload: bool = True) -> None:
        self.reload_after_save = reload and getattr(mw, "state", None) == "review"
        self._restore_main_window_undo_shortcuts()
        self._deactivate_reviewer_editor_preferences()

        if not self._editor_is_visible():
            if not self.reload_after_save:
                self._set_review_screen_visible(True)
                if not self.is_saving:
                    self._clear_editor_state()
            return

        self._set_shortcuts_enabled(False)
        if self.done_btn:
            try:
                self.done_btn.setEnabled(False)
            except RuntimeError:
                pass
        if self.editor_widget:
            try:
                self.editor_widget.hide()
            except RuntimeError:
                pass

        # Show reviewer immediately to reduce flicker during the save process
        self._set_review_screen_visible(True)

        if not self.editor:
            self._clear_editor_state()
            return

        self.is_saving = True
        save_now = getattr(
            self.editor, "call_after_note_saved", getattr(self.editor, "saveNow", None)
        )
        if callable(save_now):
            try:
                save_now(self._on_save_done)
            except Exception as e:
                logger.error(f"Error saving embedded editor note: {e}")
                self._on_save_done()
        else:
            self._on_save_done()

    def _on_save_done(self) -> None:
        try:
            self.is_saving = False
            if self.reload_after_save:
                self.reload_reviewer()
        finally:
            self.is_saving = False
            self._clear_editor_state()

    def reload_reviewer(self) -> None:
        if getattr(mw, "col", None) is None or getattr(mw, "state", None) != "review":
            return
        reviewer = mw.reviewer
        if reviewer and reviewer.card:
            timer_started = getattr(
                reviewer.card, "timer_started", getattr(reviewer.card, "timerStarted", None)
            )
            try:
                reviewer.card = mw.col.getCard(reviewer.card.id)
            except Exception as e:
                if not _is_missing_card_error(e):
                    raise
                logger.warning(
                    f"Card no longer exists after save ({getattr(reviewer.card, 'id', '?')}); advancing: {e}"
                )
                reviewer.card = None
                try:
                    reviewer.nextCard()
                except Exception as inner_e:
                    logger.error(f"Failed to advance after card deletion: {inner_e}")
                    try:
                        mw.moveToState("overview")
                    except Exception:
                        pass
                return
            if timer_started is not None:
                if hasattr(reviewer.card, "timer_started"):
                    reviewer.card.timer_started = timer_started
                else:
                    reviewer.card.timerStarted = timer_started
            if reviewer.state == "question":
                try:
                    reviewer._showQuestion()
                except Exception as e:
                    if not _is_missing_card_error(e):
                        raise
                    logger.warning(f"Failed to show question after save ({e}); advancing")
                    try:
                        reviewer.nextCard()
                    except Exception:
                        pass
            elif reviewer.state == "answer":
                try:
                    reviewer._showAnswer()
                except Exception as e:
                    if not _is_missing_card_error(e):
                        raise
                    logger.warning(f"Failed to show answer after save ({e}); advancing")
                    try:
                        reviewer.nextCard()
                    except Exception:
                        pass

    @staticmethod
    def _get_add_cards_dialog() -> Optional[Any]:
        dialogs = getattr(aqt.dialogs, "_dialogs", None)
        if not isinstance(dialogs, dict):
            return None
        entry = dialogs.get("AddCards")
        if not entry or len(entry) < 2:
            return None
        return entry[1]

    @staticmethod
    def _set_add_cards_dialog(instance: Optional[Any]) -> None:
        dialogs = getattr(aqt.dialogs, "_dialogs", None)
        if isinstance(dialogs, dict) and "AddCards" in dialogs and len(dialogs["AddCards"]) >= 2:
            dialogs["AddCards"][1] = instance

    def _close_hidden_preloaded_add_cards(self) -> None:
        add_cards = self._get_add_cards_dialog()
        if add_cards is None:
            return
        try:
            if add_cards.isVisible():
                return
        except RuntimeError:
            self._set_add_cards_dialog(None)
            return

        orig_close = getattr(add_cards, "_efdrn_original_close", None)
        try:
            if callable(orig_close):
                orig_close()
            else:
                add_cards.close()
        except Exception as e:
            logger.debug(f"Failed to close hidden preloaded AddCards: {e}")

    def _patch_dialogs_open(self) -> None:
        if getattr(aqt.dialogs, "_efdrn_wrapped", False):
            return

        original_open = aqt.dialogs.open
        original_mark_closed = aqt.dialogs.markClosed

        def patched_open(name: str, *args: Any, **kwargs: Any) -> Any:
            if name == "AddCards":
                self.cancel_add_window_preload()
            instance = original_open(name, *args, **kwargs)
            if name == "AddCards" and instance:
                try:
                    # Update deck to current review card's deck or currently selected deck/subdeck
                    reviewer = getattr(mw, "reviewer", None)
                    current_card = getattr(reviewer, "card", None)
                    if getattr(mw, "state", None) == "review" and current_card:
                        deck_id = current_card.current_deck_id()
                        self._last_synced_add_cards_deck_id = deck_id
                        if hasattr(instance, "deck_chooser"):
                            instance.deck_chooser.selected_deck_id = deck_id
                            deck_changed = getattr(
                                instance.deck_chooser, "on_deck_changed", None
                            )
                            if callable(deck_changed):
                                deck_changed(deck_id)

                    if not instance.isVisible():
                        instance.show()
                    if getattr(instance, "_efdrn_needs_screen_bounds_check", False):
                        instance._efdrn_needs_screen_bounds_check = False
                        ensure_bounds = getattr(
                            aqt.utils, "ensureWidgetInScreenBoundaries", None
                        )
                        if callable(ensure_bounds):
                            ensure_bounds(instance)
                    instance.raise_()
                    instance.activateWindow()
                except Exception as e:
                    logger.error(f"Error showing preloaded AddCards: {e}")
            return instance

        def patched_mark_closed(name: str) -> None:
            original_mark_closed(name)
            if name == "AddCards" and getattr(mw, "state", None) == "review":
                self.schedule_add_window_preload(delay_ms=2000)

        patched_open._efdrn_wrapped = True  # type: ignore[attr-defined]
        aqt.dialogs._efdrn_wrapped = True  # type: ignore[attr-defined]
        aqt.dialogs.open = patched_open
        aqt.dialogs.markClosed = patched_mark_closed

    def on_profile_did_open(self) -> None:
        self.profile_is_closing = False
        self.add_window_last_deck_id = None
        self._last_synced_add_cards_deck_id = None
        self._filter_cache.clear()

    def cancel_add_window_preload(self) -> None:
        if self.add_window_preload_timer.isActive():
            self.add_window_preload_timer.stop()

    def schedule_add_window_preload(self, delay_ms: int = 2000) -> None:
        if not self.config.get("preload_add_window", False):
            return
        if getattr(mw, "state", None) != "review":
            return
        if not getattr(mw, "col", None):
            return
        if getattr(self, "profile_is_closing", False):
            return
        if self._get_add_cards_dialog() is not None:
            return
        if self.add_window_preload_timer.isActive():
            return

        self.add_window_preload_timer.start(delay_ms)

    def _preload_add_window(self) -> None:
        if not self.config.get("preload_add_window", False):
            return
        if getattr(mw, "state", None) != "review":
            return
        if not getattr(mw, "col", None):
            return
        if getattr(self, "profile_is_closing", False):
            return
        if self._get_add_cards_dialog() is not None:
            return

        logger.debug("Preloading AddCards window...")
        has_local_show = "show" in aqt.addcards.AddCards.__dict__
        original_show = aqt.addcards.AddCards.show

        # Suppress ensureWidgetInScreenBoundaries during hidden construction so
        # restoreGeom does not start Anki's 50ms QTimer retry loop (and without
        # calling winId(), which would synchronously realize a WebEngineView on
        # the main thread). The bounds check is deferred to patched_open().
        has_utils_bounds = hasattr(aqt.utils, "ensureWidgetInScreenBoundaries")
        original_utils_bounds = getattr(
            aqt.utils, "ensureWidgetInScreenBoundaries", None
        )
        has_addcards_bounds = hasattr(aqt.addcards, "ensureWidgetInScreenBoundaries")
        original_addcards_bounds = getattr(
            aqt.addcards, "ensureWidgetInScreenBoundaries", None
        )

        aqt.addcards.AddCards.show = lambda self: None
        if has_utils_bounds:
            aqt.utils.ensureWidgetInScreenBoundaries = lambda _widget: None
        if has_addcards_bounds:
            aqt.addcards.ensureWidgetInScreenBoundaries = lambda _widget: None

        original_deck_id = None
        if getattr(mw, "col", None) is not None:
            try:
                original_deck_id = mw.col.decks.selected()
            except Exception as e:
                logger.error(f"Failed to get current deck ID before preload: {e}")

        try:
            instance = aqt.addcards.AddCards(mw)
            instance._efdrn_needs_screen_bounds_check = True
            self._set_add_cards_dialog(instance)
        except Exception as e:
            logger.error(f"Failed to preload AddCards: {e}")
        finally:
            if has_local_show:
                aqt.addcards.AddCards.show = original_show
            else:
                try:
                    del aqt.addcards.AddCards.show
                except AttributeError:
                    pass
            if has_utils_bounds:
                aqt.utils.ensureWidgetInScreenBoundaries = original_utils_bounds
            if has_addcards_bounds:
                aqt.addcards.ensureWidgetInScreenBoundaries = original_addcards_bounds
            if original_deck_id is not None and getattr(mw, "col", None) is not None:
                try:
                    mw.col.decks.select(original_deck_id)
                except Exception as e:
                    logger.error(f"Failed to restore current deck ID after preload: {e}")

    def on_add_cards_did_init(self, add_cards: aqt.addcards.AddCards) -> None:
        original_close = add_cards._close
        add_cards._efdrn_original_close = original_close

        def custom_close() -> None:
            if (
                getattr(self, "profile_is_closing", False)
                or not self.config.get("preload_add_window", False)
                or getattr(mw, "col", None) is None
            ):
                original_close()
            else:
                if hasattr(add_cards, "deck_chooser"):
                    self.add_window_last_deck_id = add_cards.deck_chooser.selected_deck_id
                save_geom = getattr(aqt.utils, "saveGeom", None)
                if callable(save_geom):
                    try:
                        save_geom(add_cards, "add")
                    except Exception:
                        pass
                add_cards.hide()
                try:
                    add_cards._load_new_note()
                except Exception as e:
                    logger.error(f"Error resetting note on close: {e}")

        add_cards._close = custom_close


efdrc = EFDRC()

if hasattr(Reviewer, "op_executed"):
    if not getattr(Reviewer.op_executed, "_efdrn_wrapped", False):
        _efdrn_original_op_executed = Reviewer.op_executed

        def _efdrn_reviewer_op_executed(
            reviewer: Reviewer, changes: Any, handler: object | None, focused: bool
        ) -> bool:
            controller = globals().get("efdrc")
            if controller and controller.should_defer_reviewer_refresh(reviewer, changes):
                # While the embedded editor is open, redrawing the hidden
                # reviewer can steal focus back via Anki's reviewer refresh
                # machinery. Let the editor stay in control and rely on the
                # normal reviewer reload when editing finishes.
                return False
            try:
                return _efdrn_original_op_executed(reviewer, changes, handler, focused)
            except Exception as e:
                # Anki can report deleted cards with different exception classes
                # across versions, so only swallow known missing-card failures.
                if not _is_missing_card_error(e):
                    raise
                logger.warning(f"Card not found during op_executed ({e}); advancing gracefully")
                try:
                    reviewer.card = None
                    reviewer.nextCard()
                except Exception as inner_e:
                    logger.error(f"Failed to advance after missing card: {inner_e}")
                    try:
                        mw.moveToState("overview")
                    except Exception:
                        pass
                return False

        _efdrn_reviewer_op_executed._efdrn_wrapped = True  # type: ignore[attr-defined]
        Reviewer.op_executed = _efdrn_reviewer_op_executed

# Harden refresh paths that are triggered from focus changes and other hooks.
# These can also raise NotFoundError when the card was deleted externally.
if hasattr(Reviewer, "refresh_if_needed") and not getattr(
    Reviewer.refresh_if_needed, "_efdrn_wrapped", False
):
    _efdrn_original_refresh_if_needed = Reviewer.refresh_if_needed

    def _efdrn_safe_refresh_if_needed(self: Reviewer) -> None:
        try:
            controller = globals().get("efdrc")
            if (
                controller
                and controller._editor_is_visible()
                and not controller.is_saving
            ):
                current_card = getattr(self, "card", None)
                current_card_id = current_card.id if current_card else None
                if current_card_id and current_card_id == controller.active_card_id:
                    # Refreshing/redrawing the hidden reviewer while the embedded
                    # editor is active can replay card audio (e.g. on window
                    # focus changes / alt-tab), which is disruptive.
                    return None
            return _efdrn_original_refresh_if_needed(self)
        except Exception as e:
            if not _is_missing_card_error(e):
                raise
            logger.warning(f"Card not found during refresh_if_needed ({e}); moving to next card")
            try:
                self.card = None
                self.nextCard()
            except Exception as inner_e:
                logger.error(f"Failed to recover from refresh missing card: {inner_e}")
                try:
                    mw.moveToState("overview")
                except Exception:
                    pass

    _efdrn_safe_refresh_if_needed._efdrn_wrapped = True  # type: ignore[attr-defined]
    Reviewer.refresh_if_needed = _efdrn_safe_refresh_if_needed

if hasattr(Reviewer, "_redraw_current_card") and not getattr(
    Reviewer._redraw_current_card, "_efdrn_wrapped", False
):
    _efdrn_original_redraw = Reviewer._redraw_current_card

    def _efdrn_safe_redraw(self: Reviewer) -> None:
        try:
            controller = globals().get("efdrc")
            if (
                controller
                and controller._editor_is_visible()
                and not controller.is_saving
            ):
                current_card = getattr(self, "card", None)
                current_card_id = current_card.id if current_card else None
                if current_card_id and current_card_id == controller.active_card_id:
                    # Avoid replaying card audio while the embedded editor owns the screen.
                    return None
            return _efdrn_original_redraw(self)
        except Exception as e:
            if not _is_missing_card_error(e):
                raise
            logger.warning(f"Card not found during _redraw_current_card ({e}); advancing")
            try:
                self.card = None
                self.nextCard()
            except Exception as inner_e:
                logger.error(f"Failed to recover from redraw missing card: {inner_e}")
                try:
                    mw.moveToState("overview")
                except Exception:
                    pass

    _efdrn_safe_redraw._efdrn_wrapped = True  # type: ignore[attr-defined]
    Reviewer._redraw_current_card = _efdrn_safe_redraw

if not getattr(anki.template.TemplateRenderContext._partially_render, "_efdrn_wrapped", False):
    _efdrn_original_partially_render = anki.template.TemplateRenderContext._partially_render

    def _efdrn_partially_render(
        self: anki.template.TemplateRenderContext,
    ) -> anki.template.PartiallyRenderedCard:
        controller = globals().get("efdrc")
        if (
            controller
            and not self._browser
            and getattr(self, "_template", None) is None
        ):
            try:
                modified_template = controller.editable_template_for_card(self.card())
            except Exception:
                modified_template = None
            if modified_template is not None:
                try:
                    # Force the template's internal ord to match the card's actual ord.
                    # This prevents Anki's backend from incorrectly assuming it's rendering Cloze 1
                    # (which happens because Cloze templates inherently have ord=0).
                    modified_template["ord"] = self._card.ord
                    out = self._col._backend.render_uncommitted_card_legacy(
                        note=self._note._to_backend_note(),
                        card_ord=self._card.ord,
                        template=to_json_bytes(modified_template),
                        fill_empty=self._fill_empty,
                        partial_render=True,
                    )
                    return anki.template.PartiallyRenderedCard.from_proto(out)
                except Exception as e:
                    logger.warning(f"Fallback to default template render after error: {e}")
        return _efdrn_original_partially_render(self)

    _efdrn_partially_render._efdrn_wrapped = True  # type: ignore[attr-defined]
    anki.template.TemplateRenderContext._partially_render = _efdrn_partially_render

if (
    hasattr(aqt, "addcards")
    and hasattr(aqt.addcards, "AddCards")
    and hasattr(aqt.addcards.AddCards, "on_notetype_change")
    and not getattr(aqt.addcards.AddCards.on_notetype_change, "_efdrn_wrapped", False)
):
    _efdrn_original_on_notetype_change = aqt.addcards.AddCards.on_notetype_change

    def _efdrn_addcards_on_notetype_change(
        self: aqt.addcards.AddCards, notetype_id: Any, update_deck: bool = True
    ) -> None:
        reviewer = getattr(mw, "reviewer", None)
        current_card = getattr(reviewer, "card", None)
        if getattr(mw, "state", None) == "review" and current_card and getattr(mw, "col", None) is not None:
            update_deck = False
        _efdrn_original_on_notetype_change(self, notetype_id, update_deck)

    _efdrn_addcards_on_notetype_change._efdrn_wrapped = True  # type: ignore[attr-defined]
    aqt.addcards.AddCards.on_notetype_change = _efdrn_addcards_on_notetype_change

mw.addonManager.setWebExports(__name__, r"web/.*")
