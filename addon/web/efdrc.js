(function() {
    window.EFDRC = {
        config: {
            modifier: 'Ctrl',
            action: 'Click',
            mode: 'reviewer',
            isImageOcclusion: false,
            showOutline: false
        },
        _triggerListener: null,
        _triggerEventType: null,
        _keydownListener: null,
        _keyupListener: null,
        _blurListener: null,
        isImageOcclusionTarget: function(element) {
            const mediaTags = new Set([
                'img',
                'svg',
                'image',
                'canvas',
                'path',
                'rect',
                'ellipse',
                'polygon',
                'g',
                'use'
            ]);

            let el = element && element.nodeType !== 1 ? element.parentElement : element;
            while (el && el !== document.body) {
                const tagName = (el.tagName || '').toLowerCase();
                if (mediaTags.has(tagName)) {
                    return true;
                }
                if (
                    el.id === 'image' ||
                    (el.classList && (
                        el.classList.contains('image-occlusion') ||
                        el.classList.contains('canvas-container') ||
                        el.classList.contains('upper-canvas') ||
                        el.classList.contains('lower-canvas')
                    ))
                ) {
                    return true;
                }
                el = el.parentElement;
            }

            return false;
        },
        cloneBottomBarButton: function(button) {
            const clonedButton = button.cloneNode(true);
            clonedButton.title = 'Shortcut key: N';

            if (clonedButton.tagName === 'INPUT') {
                clonedButton.value = 'Edit (N)';
            } else {
                clonedButton.textContent = 'Edit (N)';
            }

            return clonedButton;
        },
        injectNativeButton: function() {
            const editBtn = document.querySelector("button[onclick*=\"pycmd('edit')\"], input[onclick*=\"pycmd('edit')\"]");
            const editCell = editBtn ? editBtn.closest('td') : null;
            const middle = document.getElementById('middle');
            if (!editBtn || !editCell || !middle || document.getElementById('efdrc-native-edit-cell')) {
                return;
            }

            const nativeBtn = this.cloneBottomBarButton(editBtn);
            nativeBtn.id = 'efdrc-native-edit';
            nativeBtn.style.marginLeft = '0';
            nativeBtn.onclick = (event) => {
                window.pycmd('EFDRC!edit_native');
                event.preventDefault();
                event.stopPropagation();
            };

            const editGroup = document.createElement('div');
            editGroup.id = 'efdrc-native-edit-cell';
            editGroup.style.display = 'inline-flex';
            editGroup.style.alignItems = 'flex-start';
            editGroup.style.whiteSpace = 'nowrap';
            editGroup.appendChild(editBtn);
            editGroup.appendChild(nativeBtn);
            editCell.replaceChildren(editGroup);

            const placeholderCell = document.createElement('td');
            placeholderCell.id = 'efdrc-native-edit-spacer';
            placeholderCell.className = 'stat';
            placeholderCell.align = 'center';
            placeholderCell.vAlign = 'top';
            placeholderCell.setAttribute('aria-hidden', 'true');

            const placeholderBtn = this.cloneBottomBarButton(editBtn);
            placeholderBtn.tabIndex = -1;
            placeholderBtn.disabled = true;
            placeholderBtn.style.marginLeft = '0';
            placeholderBtn.style.visibility = 'hidden';
            placeholderBtn.style.pointerEvents = 'none';
            placeholderCell.appendChild(placeholderBtn);

            middle.insertAdjacentElement('afterend', placeholderCell);
        },
        _detachListeners: function() {
            if (this._triggerListener && this._triggerEventType) {
                document.removeEventListener(this._triggerEventType, this._triggerListener, true);
                this._triggerListener = null;
                this._triggerEventType = null;
            }
            if (this._keydownListener) {
                window.removeEventListener('keydown', this._keydownListener);
                this._keydownListener = null;
            }
            if (this._keyupListener) {
                window.removeEventListener('keyup', this._keyupListener);
                this._keyupListener = null;
            }
            if (this._blurListener) {
                window.removeEventListener('blur', this._blurListener);
                this._blurListener = null;
            }
        },
        _syncBodyClasses: function() {
            if (!document.body) {
                return;
            }
            if (this.config.showOutline) {
                document.body.classList.add('efdrc-outlines');
            } else {
                document.body.classList.remove('efdrc-outlines');
            }
            if (this.config.modifier === 'None') {
                document.body.classList.add('efdrc-active');
            } else {
                document.body.classList.remove('efdrc-active');
            }
        },
        updateConfig: function(conf) {
            if (!conf) {
                return;
            }
            const prevAction = this.config.action;
            this.config = Object.assign({}, this.config, conf);
            if (this.config.mode === 'bottom') {
                return;
            }
            if (prevAction !== this.config.action || !this._triggerListener) {
                this.setup();
                return;
            }
            this._syncBodyClasses();
        },
        setup: function(conf) {
            if (conf) {
                this.config = Object.assign({}, this.config, conf);
            }

            if (this.config.mode === 'bottom') {
                this.injectNativeButton();
                return;
            }

            this._detachListeners();
            this._syncBodyClasses();

            this._triggerListener = (event) => {
                const modifierMap = {
                    'Ctrl': event.ctrlKey || event.metaKey,
                    'Shift': event.shiftKey,
                    'Alt': event.altKey,
                    'None': true
                };

                if (modifierMap[this.config.modifier]) {
                    let el = event.target;
                    if (el && el.nodeType !== 1) {
                        el = el.parentElement;
                    }
                    while (el && el !== document.body) {
                        if (el.hasAttribute && el.hasAttribute('data-efdrc-idx')) {
                            const idx = el.getAttribute('data-efdrc-idx');
                            window.pycmd('EFDRC!edit#' + idx);
                            event.preventDefault();
                            event.stopPropagation();
                            return;
                        }
                        if (this.config.isImageOcclusion && this.isImageOcclusionTarget(el)) {
                            window.pycmd('EFDRC!edit_native');
                            event.preventDefault();
                            event.stopPropagation();
                            return;
                        }
                        el = el.parentElement;
                    }
                }
            };

            this._triggerEventType = this.config.action === 'DoubleClick' ? 'dblclick' : 'click';
            document.addEventListener(this._triggerEventType, this._triggerListener, true);

            const updateActiveState = (e, isDown) => {
                if (!document.body) {
                    return;
                }
                const keys = {
                    'Ctrl': ['Control', 'Meta'],
                    'Shift': ['Shift'],
                    'Alt': ['Alt']
                };
                if (this.config.modifier === 'None') {
                    document.body.classList.add('efdrc-active');
                } else if ((keys[this.config.modifier] || []).includes(e.key)) {
                    if (isDown) document.body.classList.add('efdrc-active');
                    else document.body.classList.remove('efdrc-active');
                }
            };

            this._keydownListener = (e) => updateActiveState(e, true);
            this._keyupListener = (e) => updateActiveState(e, false);
            this._blurListener = () => {
                if (document.body && this.config.modifier !== 'None') {
                    document.body.classList.remove('efdrc-active');
                }
            };

            window.addEventListener('keydown', this._keydownListener);
            window.addEventListener('keyup', this._keyupListener);
            window.addEventListener('blur', this._blurListener);
        }
    };
})();
