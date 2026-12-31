import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _install_anki_stubs():
    """Install lightweight Anki/Qt stubs so addon modules can be tested headless."""
    class DummySignal:
        def __init__(self):
            self._slots = []

        def connect(self, slot):
            if slot not in self._slots:
                self._slots.append(slot)

        def disconnect(self, slot):
            if slot in self._slots:
                self._slots.remove(slot)

        def emit(self, *args, **kwargs):
            for slot in list(self._slots):
                slot(*args, **kwargs)

    class DummyTimer:
        def __init__(self, parent=None):
            self._active = False
            self._single_shot = False
            self.timeout = DummySignal()
            self.started_with = []

        def setSingleShot(self, val):
            self._single_shot = val

        def isActive(self):
            return self._active

        def start(self, ms):
            self._active = True
            self.started_with.append(ms)

        def stop(self):
            self._active = False

        @staticmethod
        def singleShot(ms, fn):
            pass

    class DummyObject:
        def __init__(self, *args, **kwargs):
            self.destroyed = DummySignal()

    class DummyWidget(DummyObject):
        def __init__(self, *args, **kwargs):
            super().__init__()
            self._hidden = True
            self._visible = False
            self._enabled = True

        def hide(self):
            self._hidden = True
            self._visible = False

        def show(self):
            self._hidden = False
            self._visible = True

        def isHidden(self):
            return self._hidden

        def isVisible(self):
            return self._visible

        def setVisible(self, v):
            self._visible = bool(v)
            self._hidden = not bool(v)

        def setEnabled(self, v):
            self._enabled = bool(v)

        def setFocus(self):
            pass

        def deleteLater(self):
            pass

        def findChildren(self, _cls):
            return []

    class DummyAction(DummyObject):
        def __init__(self, *args, **kwargs):
            super().__init__()
            self.triggered = DummySignal()
            self._shortcuts = []

        def shortcuts(self):
            return list(self._shortcuts)

        def setShortcuts(self, sc):
            self._shortcuts = list(sc)

    class DummyMenu:
        def __init__(self):
            self.actions = []

        def addAction(self, action):
            self.actions.append(action)

    class DummyAddonManager:
        def __init__(self):
            self.config = {}
            self.meta = {}
            self.web_exports = []

        def addonFromModule(self, _name):
            return "efdrn"

        def getConfig(self, _name):
            return dict(self.config)

        def writeConfig(self, _name, cfg):
            self.config = dict(cfg)

        def setConfigAction(self, _name, _fn):
            pass

        def setWebExports(self, _name, pattern):
            self.web_exports.append(pattern)

    class DummyDialogs:
        def __init__(self):
            self._dialogs = {"AddCards": [None, None]}

        def open(self, name, *args, **kwargs):
            return self._dialogs[name][1]

        def markClosed(self, name):
            self._dialogs[name][1] = None

    class DummyAddCards(DummyWidget):
        def __init__(self, mw_arg):
            super().__init__()
            self.mw = mw_arg
            self.win_id_called = False
            self.original_close_called = False
            self.load_new_note_called = False
            self.deck_chooser = types.SimpleNamespace(
                selected_deck_id=1, on_deck_changed=None
            )
            # Simulate Anki's restoreGeom -> ensureWidgetInScreenBoundaries
            aqt_utils.ensureWidgetInScreenBoundaries(self)
            self.show()

        def winId(self):
            self.win_id_called = True
            return 12345

        def raise_(self):
            pass

        def activateWindow(self):
            pass

        def _close(self):
            self.original_close_called = True

        def _load_new_note(self):
            self.load_new_note_called = True

    class DummyReviewer:
        def __init__(self):
            self.card = None
            self.state = "question"
            self.web = types.SimpleNamespace(eval=lambda _js: None)

        def op_executed(self, changes, handler, focused):
            return True

        def refresh_if_needed(self):
            pass

        def _redraw_current_card(self):
            pass

        def nextCard(self):
            pass

        def _showQuestion(self):
            pass

        def _showAnswer(self):
            pass

    class DummyReviewerBottomBar:
        pass

    class DummyEditor:
        def __init__(self, mw_arg, widget, parentWindow=None, **kwargs):
            self.mw = mw_arg
            self.widget = widget
            self.note = None
            self.card = None
            self.currentField = 0
            self.last_field_index = 0
            self.web = types.SimpleNamespace(
                setFocus=lambda: None,
                eval=lambda _js: None,
                triggerPageAction=lambda _act: None,
            )

        def setupShortcuts(self):
            pass

        def mungeHTML(self, txt):
            return txt

        def onBridgeCmd(self, cmd):
            return ("super", cmd)

        def cleanup(self):
            pass

        def loadNote(self, focusTo=None):
            pass

        def _check_and_update_duplicate_display_async(self):
            pass

    class DummyTemplateRenderContext:
        def _partially_render(self):
            return "original_render"

    anki_mod = types.ModuleType("anki")
    anki_hooks = types.ModuleType("anki.hooks")
    anki_hooks.field_filter = []
    anki_mod.hooks = anki_hooks

    anki_cards = types.ModuleType("anki.cards")
    anki_cards.Card = object
    anki_notes = types.ModuleType("anki.notes")
    anki_notes.Note = object

    anki_template = types.ModuleType("anki.template")
    anki_template.TemplateRenderContext = DummyTemplateRenderContext
    anki_template.PartiallyRenderedCard = types.SimpleNamespace(from_proto=lambda x: x)
    anki_mod.template = anki_template

    anki_utils = types.ModuleType("anki.utils")
    anki_utils.to_json_bytes = lambda obj: json.dumps(obj).encode("utf-8")

    aqt_mod = types.ModuleType("aqt")
    aqt_qt = types.ModuleType("aqt.qt")
    aqt_qt.QObject = DummyObject
    aqt_qt.pyqtSignal = DummySignal
    aqt_qt.QTimer = DummyTimer
    aqt_qt.QWidget = DummyWidget
    aqt_qt.QPushButton = DummyWidget
    aqt_qt.QShortcut = DummyObject
    aqt_qt.QKeySequence = types.SimpleNamespace(
        StandardKey=types.SimpleNamespace(Undo="Undo", Redo="Redo"),
        SequenceFormat=types.SimpleNamespace(PortableText=1),
    )
    aqt_qt.QAction = DummyAction
    aqt_qt.QDialog = DummyWidget
    aqt_qt.QVBoxLayout = lambda *a, **k: types.SimpleNamespace(
        setContentsMargins=lambda *a: None,
        setSpacing=lambda *a: None,
        addWidget=lambda *a: None,
        addLayout=lambda *a: None,
        addStretch=lambda *a: None,
    )
    aqt_qt.QHBoxLayout = aqt_qt.QVBoxLayout
    aqt_qt.QTabWidget = DummyWidget
    aqt_qt.QDialogButtonBox = types.SimpleNamespace(
        StandardButton=types.SimpleNamespace(Ok=1, Cancel=2)
    )
    aqt_qt.QSizePolicy = types.SimpleNamespace(
        Policy=types.SimpleNamespace(Expanding=1)
    )
    aqt_qt.QLabel = DummyWidget
    aqt_qt.Qt = types.SimpleNamespace(
        ShortcutContext=types.SimpleNamespace(WindowShortcut=1),
        ItemDataRole=types.SimpleNamespace(UserRole=256),
        CheckState=types.SimpleNamespace(Checked=2, Unchecked=0),
        ScrollBarPolicy=types.SimpleNamespace(ScrollBarAlwaysOff=1, ScrollBarAsNeeded=0),
        TextFormat=types.SimpleNamespace(RichText=1),
        AlignmentFlag=types.SimpleNamespace(AlignCenter=1, AlignHCenter=2),
        AspectRatioMode=types.SimpleNamespace(KeepAspectRatio=1),
        TransformationMode=types.SimpleNamespace(SmoothTransformation=1),
        CursorShape=types.SimpleNamespace(PointingHandCursor=1),
    )
    aqt_qt.QWebEnginePage = types.SimpleNamespace(
        WebAction=types.SimpleNamespace(Undo=1, Redo=2)
    )
    aqt_qt.QScrollArea = DummyWidget
    aqt_qt.QGroupBox = DummyWidget
    aqt_qt.QGridLayout = aqt_qt.QVBoxLayout
    aqt_qt.QCheckBox = DummyWidget
    aqt_qt.QComboBox = DummyWidget
    aqt_qt.QTreeWidget = DummyWidget
    aqt_qt.QTreeWidgetItem = DummyWidget
    aqt_qt.QTextEdit = DummyWidget
    aqt_qt.QTextCursor = types.SimpleNamespace(MoveOperation=types.SimpleNamespace(End=1))
    aqt_qt.QFontDatabase = types.SimpleNamespace(
        SystemFont=types.SimpleNamespace(FixedFont=1),
        systemFont=lambda _x: None,
    )
    aqt_qt.QApplication = types.SimpleNamespace(clipboard=lambda: None)
    aqt_qt.QLineEdit = DummyWidget
    aqt_qt.QPixmap = DummyWidget
    aqt_qt.qconnect = lambda sig, slot: sig.connect(slot)

    aqt_editor = types.ModuleType("aqt.editor")
    aqt_editor.Editor = DummyEditor
    aqt_editor.EditorMode = types.SimpleNamespace(EDIT_CURRENT=1)

    aqt_reviewer = types.ModuleType("aqt.reviewer")
    aqt_reviewer.Reviewer = DummyReviewer
    aqt_reviewer.ReviewerBottomBar = DummyReviewerBottomBar

    aqt_utils = types.ModuleType("aqt.utils")
    aqt_utils.tooltips = []
    aqt_utils.tooltip = lambda msg: aqt_utils.tooltips.append(msg)
    aqt_utils.bounds_checks = []
    aqt_utils.ensureWidgetInScreenBoundaries = lambda w: aqt_utils.bounds_checks.append(w)
    aqt_utils.saved_geoms = []
    aqt_utils.saveGeom = lambda w, key: aqt_utils.saved_geoms.append((w, key))
    aqt_utils.openLink = lambda _url: None

    aqt_webview = types.ModuleType("aqt.webview")
    aqt_webview.WebContent = object
    aqt_webview.AnkiWebView = DummyWidget

    aqt_addcards = types.ModuleType("aqt.addcards")
    aqt_addcards.AddCards = DummyAddCards

    gui_hooks = types.SimpleNamespace(
        webview_did_receive_js_message=[],
        reviewer_did_show_question=[],
        reviewer_did_show_answer=[],
        state_shortcuts_will_change=[],
        state_did_change=[],
        profile_will_close=[],
        profile_did_open=[],
        add_cards_did_init=[],
        webview_will_set_content=[],
        main_window_did_init=[],
        editor_did_fire_typing_timer=lambda _note: None,
    )

    mw = types.SimpleNamespace(
        addonManager=DummyAddonManager(),
        form=types.SimpleNamespace(menuTools=DummyMenu()),
        col=types.SimpleNamespace(
            decks=types.SimpleNamespace(selected=lambda: 1, select=lambda _did: None),
            update_note=lambda _note: None,
        ),
        pm=types.SimpleNamespace(profile={}),
        state="deckBrowser",
        reviewer=DummyReviewer(),
        web=DummyWidget(),
        backend=None,
        centralWidget=lambda: None,
        onEditCurrent=lambda: None,
        moveToState=lambda _s: None,
    )

    aqt_mod.mw = mw
    aqt_mod.gui_hooks = gui_hooks
    aqt_mod.dialogs = DummyDialogs()
    aqt_mod.editor = aqt_editor
    aqt_mod.reviewer = aqt_reviewer
    aqt_mod.utils = aqt_utils
    aqt_mod.webview = aqt_webview
    aqt_mod.addcards = aqt_addcards

    modules = {
        "anki": anki_mod,
        "anki.hooks": anki_hooks,
        "anki.cards": anki_cards,
        "anki.notes": anki_notes,
        "anki.template": anki_template,
        "anki.utils": anki_utils,
        "aqt": aqt_mod,
        "aqt.qt": aqt_qt,
        "aqt.editor": aqt_editor,
        "aqt.reviewer": aqt_reviewer,
        "aqt.utils": aqt_utils,
        "aqt.webview": aqt_webview,
        "aqt.addcards": aqt_addcards,
    }
    return modules, aqt_mod, mw, aqt_utils, DummyAddCards


def _load_addon_modules():
    modules, aqt_mod, mw, aqt_utils, DummyAddCards = _install_anki_stubs()
    saved = {k: sys.modules.get(k) for k in list(modules.keys()) + [
        "addon", "addon.utils", "addon.log_handler", "addon.editor",
        "addon.config", "addon.config_settings", "addon.config_log",
        "addon.config_support", "addon.reviewer",
    ]}
    for k, v in modules.items():
        sys.modules[k] = v

    pkg = types.ModuleType("addon")
    pkg.__path__ = [str(ROOT / "addon")]
    sys.modules["addon"] = pkg

    loaded = {}
    for mod_name in (
        "log_handler",
        "utils",
        "editor",
        "config_settings",
        "config_support",
        "config_log",
        "config",
        "reviewer",
    ):
        full_name = f"addon.{mod_name}"
        spec = importlib.util.spec_from_file_location(
            full_name, ROOT / "addon" / f"{mod_name}.py"
        )
        mod = importlib.util.module_from_spec(spec)
        sys.modules[full_name] = mod
        assert spec.loader is not None
        spec.loader.exec_module(mod)
        loaded[mod_name] = mod

    def cleanup():
        for k, prev in saved.items():
            if prev is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = prev

    return loaded, aqt_mod, mw, aqt_utils, DummyAddCards, cleanup


class TemplateAndExclusionEdgeCaseTests(unittest.TestCase):
    def setUp(self):
        (
            self.mods,
            self.aqt,
            self.mw,
            self.aqt_utils,
            self.DummyAddCards,
            self._cleanup,
        ) = _load_addon_modules()
        self.utils = self.mods["utils"]

    def tearDown(self):
        self._cleanup()

    def test_template_rewrite_skips_attributes_scripts_styles_and_comments(self):
        tpl = (
            '<a href="https://dict.example/{{Front}}">{{Front}}</a>'
            '<img src="{{Img}}">'
            '<script>const w = "{{Front}}";</script>'
            '<style>/* {{Front}} */</style>'
            '<!-- {{Front}} -->'
            '<div>{{Back}}</div>'
        )
        out = self.utils.add_edit_filter_to_template(tpl, {"Front", "Back", "Img"})
        self.assertIn('href="https://dict.example/{{Front}}"', out)
        self.assertIn('<img src="{{Img}}">', out)
        self.assertIn('const w = "{{Front}}";', out)
        self.assertIn('/* {{Front}} */', out)
        self.assertIn('<!-- {{Front}} -->', out)
        self.assertIn('>{{edit:Front}}</a>', out)
        self.assertIn('<div>{{edit:Back}}</div>', out)

    def test_corrupted_exclusions_config_does_not_crash(self):
        model = {"id": 1, "name": "Basic", "flds": [{"name": "Front", "ord": 0}]}
        bad_cfg = {"exclusions": None, "exclusions_v2": "invalid"}
        self.assertFalse(self.utils.note_type_disabled(model, bad_cfg))
        self.assertFalse(self.utils.field_disabled(model, {"name": "Front", "ord": 0}, bad_cfg))
        self.assertFalse(self.utils.template_disabled(model, {"name": "Card 1", "ord": 0}, bad_cfg))


class EditorAndLogEdgeCaseTests(unittest.TestCase):
    def setUp(self):
        (
            self.mods,
            self.aqt,
            self.mw,
            self.aqt_utils,
            self.DummyAddCards,
            self._cleanup,
        ) = _load_addon_modules()

    def tearDown(self):
        self._cleanup()

    def test_editor_rejects_negative_and_oob_field_indices(self):
        editor_cls = self.mods["editor"].EmbeddedReviewerEditor
        ed = editor_cls(self.mw, object(), self.mw)
        ed.note = types.SimpleNamespace(id=42, fields=["FrontVal", "BackVal"])

        ed.onBridgeCmd("key:-1:42:OVERWRITE")
        self.assertEqual(ed.note.fields, ["FrontVal", "BackVal"])

        ed.onBridgeCmd("key:99:42:OVERWRITE")
        self.assertEqual(ed.note.fields, ["FrontVal", "BackVal"])

        ed.onBridgeCmd("key:0:42:Updated")
        self.assertEqual(ed.note.fields, ["Updated", "BackVal"])

    def test_log_signal_disconnect_stops_notifications(self):
        lh = self.mods["log_handler"]
        calls = []

        def slot():
            calls.append(1)

        lh.connect_log_signal(slot)
        lh.logger.info("first")
        self.assertEqual(len(calls), 1)

        lh.disconnect_log_signal(slot)
        lh.logger.info("second")
        self.assertEqual(len(calls), 1)


class ReviewerAndPreloadEdgeCaseTests(unittest.TestCase):
    def setUp(self):
        (
            self.mods,
            self.aqt,
            self.mw,
            self.aqt_utils,
            self.DummyAddCards,
            self._cleanup,
        ) = _load_addon_modules()
        self.reviewer_mod = self.mods["reviewer"]
        self.efdrc = self.reviewer_mod.efdrc

    def tearDown(self):
        self._cleanup()

    def test_addcards_never_preloaded_at_startup_or_profile_open(self):
        self.assertFalse(self.efdrc.add_window_preload_timer.isActive())
        self.assertIsNone(self.efdrc._get_add_cards_dialog())

        # Even if user has preload_add_window enabled, profile_did_open must NOT preload at startup.
        self.efdrc.config["preload_add_window"] = True
        self.mw.state = "deckBrowser"
        self.efdrc.on_profile_did_open()
        self.assertFalse(self.efdrc.add_window_preload_timer.isActive())
        self.assertIsNone(self.efdrc._get_add_cards_dialog())

    def test_addcards_preload_does_not_call_winid_and_defers_bounds_check(self):
        self.assertFalse(hasattr(self.efdrc, "_force_window_handle"))
        self.efdrc.config["preload_add_window"] = True
        self.mw.state = "review"

        self.efdrc._preload_add_window()
        instance = self.efdrc._get_add_cards_dialog()
        self.assertIsNotNone(instance)
        self.assertFalse(instance.win_id_called)
        self.assertFalse(instance.isVisible())
        # ensureWidgetInScreenBoundaries was suppressed during hidden construction
        self.assertEqual(self.aqt_utils.bounds_checks, [])
        self.assertTrue(getattr(instance, "_efdrn_needs_screen_bounds_check", False))

        # Opening AddCards shows it and runs the deferred bounds check once
        opened = self.aqt.dialogs.open("AddCards")
        self.assertIs(opened, instance)
        self.assertTrue(instance.isVisible())
        self.assertEqual(self.aqt_utils.bounds_checks, [instance])
        self.assertFalse(getattr(instance, "_efdrn_needs_screen_bounds_check", False))

    def test_addcards_close_calls_original_when_preload_disabled(self):
        self.efdrc.config["preload_add_window"] = False
        instance = self.DummyAddCards(self.mw)
        self.efdrc.on_add_cards_did_init(instance)
        instance._close()
        self.assertTrue(instance.original_close_called)

    def test_addcards_close_hides_and_saves_geom_when_preload_enabled(self):
        self.efdrc.config["preload_add_window"] = True
        instance = self.DummyAddCards(self.mw)
        self.efdrc.on_add_cards_did_init(instance)
        instance._close()
        self.assertFalse(instance.original_close_called)
        self.assertFalse(instance.isVisible())
        self.assertTrue(instance.load_new_note_called)
        self.assertIn((instance, "add"), self.aqt_utils.saved_geoms)

    def test_field_filter_respects_auto_enable_false_and_non_review(self):
        model = {"id": 10, "name": "Basic", "flds": [{"name": "Front", "ord": 0}]}
        note = types.SimpleNamespace(model=lambda: model)
        card = types.SimpleNamespace(
            id=101, note=lambda: note, template=lambda: {"name": "Card 1", "ord": 0}
        )
        ctx = types.SimpleNamespace(card=lambda: card, note=lambda: note, _browser=False)

        self.mw.state = "review"
        self.mw.reviewer.card = card
        self.efdrc.config["auto_enable"] = False

        # Unfiltered field must NOT be wrapped when auto_enable is False
        self.assertEqual(self.efdrc.on_field_filter("Hello", "Front", "", ctx), "Hello")
        # Explicit edit: filter MUST still wrap
        self.assertIn('data-efdrc-idx="0"', self.efdrc.on_field_filter("Hello", "Front", "edit", ctx))

        # Browser preview must NOT wrap unfiltered fields even when auto_enable is True
        self.efdrc.config["auto_enable"] = True
        browser_ctx = types.SimpleNamespace(card=lambda: card, note=lambda: note, _browser=True)
        self.assertEqual(self.efdrc.on_field_filter("Hello", "Front", "", browser_ctx), "Hello")

        # Missing card must NOT poison _filter_cache
        none_ctx = types.SimpleNamespace(card=lambda: None, note=lambda: note, _browser=False)
        self.assertEqual(self.efdrc.on_field_filter("Hello", "Front", "", none_ctx), "Hello")
        self.assertEqual(self.efdrc._filter_cache, {})

    def test_wrap_handles_double_wrap_empty_and_block_elements(self):
        model = {"id": 10, "name": "Basic", "flds": [{"name": "Front", "ord": 0}]}
        ctx = types.SimpleNamespace(note=lambda: types.SimpleNamespace(model=lambda: model))

        wrapped = self.efdrc._wrap("Hello", "Front", ctx)
        self.assertEqual(wrapped, '<span data-efdrc-idx="0">Hello</span>')
        # Calling _wrap again does not double-wrap
        self.assertEqual(self.efdrc._wrap(wrapped, "Front", ctx), wrapped)

        # Empty field with multi-class ai-hints-json is marked empty
        ai_html = '<div class="meta ai-hints-json">{"hint": 1}</div>'
        wrapped_ai = self.efdrc._wrap(ai_html, "Front", ctx)
        self.assertIn('class="efdrc-empty"', wrapped_ai)

        # Block element uses <div>
        wrapped_hr = self.efdrc._wrap("a<hr>b", "Front", ctx)
        self.assertTrue(wrapped_hr.startswith('<div data-efdrc-idx="0">'))

    def test_hide_editor_recovers_is_saving_when_save_now_raises(self):
        self.efdrc.editor_widget = self.aqt.mw.web.__class__()
        self.efdrc.editor_widget.show()

        def failing_save(_cb):
            raise RuntimeError("webview dead")

        self.efdrc.editor = types.SimpleNamespace(saveNow=failing_save)
        self.efdrc.hide_editor(reload=False)
        self.assertFalse(self.efdrc.is_saving)

    def test_undo_restore_persists_reverted_note(self):
        persisted = []
        self.mw.col.update_note = lambda n: persisted.append(dict(n))

        class FakeNote(dict):
            def model(self):
                return {"flds": [{"name": "Front"}, {"name": "Back"}]}

        note = FakeNote(Front="Edited", Back="Same")
        card = types.SimpleNamespace(id=55)
        self.mw.reviewer.card = card
        self.efdrc.config["enable_undo"] = True
        self.efdrc.config["undo_style"] = "per_field"
        self.efdrc.note_snapshot = {"Front": "Original", "Back": "Same"}
        self.efdrc.editor_widget = self.aqt.mw.web.__class__()
        self.efdrc.editor_widget.show()
        self.efdrc.editor = types.SimpleNamespace(
            note=note,
            currentField=0,
            last_field_index=0,
            saveNow=lambda cb: cb(),
            set_note=lambda _n, focusTo=0: None,
        )

        self.efdrc._on_card_restore_undo()
        self.assertEqual(note["Front"], "Original")
        self.assertEqual(len(persisted), 1)
        self.assertEqual(persisted[0]["Front"], "Original")

    def test_should_defer_reviewer_refresh_has_no_3_edit_cap_and_respects_study_queues(self):
        card = types.SimpleNamespace(id=77)
        reviewer = types.SimpleNamespace(card=card)
        self.efdrc.active_card_id = 77
        self.efdrc.editor_widget = self.aqt.mw.web.__class__()
        self.efdrc.editor_widget.show()
        self.efdrc.is_saving = False

        text_change = types.SimpleNamespace(note_text=True, study_queues=False)
        for _ in range(10):
            self.assertTrue(self.efdrc.should_defer_reviewer_refresh(reviewer, text_change))

        queue_change = types.SimpleNamespace(note_text=True, study_queues=True)
        self.assertFalse(self.efdrc.should_defer_reviewer_refresh(reviewer, queue_change))


class JsAssetEdgeCaseTests(unittest.TestCase):
    def test_js_has_idempotent_setup_update_config_and_text_node_guard(self):
        js = (ROOT / "addon" / "web" / "efdrc.js").read_text()
        self.assertIn("_detachListeners:", js)
        self.assertIn("updateConfig:", js)
        self.assertIn("el.nodeType !== 1", js)
        self.assertIn("this.config.modifier !== 'None'", js)


if __name__ == "__main__":
    unittest.main()
