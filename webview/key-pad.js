window.MiniKeyboard = {
    mods: new Set(),

    init(toggleBtn, container, onSend) {
        const rows = [
            [['Ctrl', 'ctrl', true], ['Alt', 'alt', true], ['Shift', 'shift', true], ['Super', 'meta_l', true], ['Ctrl+Alt+Del', 'ctrl-alt-delete']],
            [['Esc', 'esc'], ['Tab', 'tab'], ['Del', 'delete'], ['F1', 'f1'], ['F2', 'f2'], ['F3', 'f3'], ['F4', 'f4'], ['F5', 'f5'], ['F6', 'f6'], ['F7', 'f7']]
        ];

        container.replaceChildren(...rows.map(row => {
            const div = document.createElement('div');
            div.className = 'kbd-row';
            div.append(...row.map(([label, code, isMod]) => {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.textContent = label;
                if (code === 'ctrl-alt-delete') btn.className = 'kbd-send';

                btn.addEventListener('click', () => {
                    if (isMod) {
                        this.mods.has(code) ? this.mods.delete(code) : this.mods.add(code);
                        btn.classList.toggle('mod-active', this.mods.has(code));
                        return;
                    }
                    const combo = [...this.mods, code].join('-');
                    this.clearMods(container);
                    onSend(combo);
                });
                return btn;
            }));
            return div;
        }));

        // Если на панели "залипли" Ctrl/Alt/Super, можно нажать букву или цифру на физической клавиатуре
        document.addEventListener('keydown', (e) => {
            if (!container.classList.contains('open')) return;
            if (e.key === 'Escape') {
                close();
                return;
            }
            if (this.mods.size === 0) return;

            const qcode = this.mapPhysicalKey(e.code);
            if (!qcode) return;

            e.preventDefault();
            const combo = [...this.mods, qcode].join('-');
            this.clearMods(container);
            onSend(combo);
        });

        const close = () => {
            container.classList.remove('open');
            toggleBtn.classList.remove('open');
            this.clearMods(container);
        };

        toggleBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            if (toggleBtn.disabled) return;
            const opened = container.classList.toggle('open');
            toggleBtn.classList.toggle('open', opened);
        });

        container.addEventListener('click', e => e.stopPropagation());
        document.addEventListener('click', close);
        window.addEventListener('blur', close);
    },

    mapPhysicalKey(code) {
        if (code.startsWith('Key')) return code.slice(3).toLowerCase();   // KeyT -> t
        if (code.startsWith('Digit')) return code.slice(5);              // Digit1 -> 1
        if (/^F([1-9]|1[0-2])$/.test(code)) return code.toLowerCase();   // F1..F12 -> f1..f12
        const special = {
            Enter: 'ret', Tab: 'tab', Backspace: 'backspace', Delete: 'delete',
            Space: 'spc', ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right'
        };
        return special[code] || null;
    },

    clearMods(container) {
        this.mods.clear();
        container.querySelectorAll('.mod-active').forEach(b => b.classList.remove('mod-active'));
    }
};
