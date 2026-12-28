window.UsbMenu = {
    selectedImg: null,
    selectedAttached: false,

    init(toggleBtn, dialog, getSelectedVm, resolveHost) {
        const list = dialog.querySelector('#usb-dlg-list');
        const vmTitle = dialog.querySelector('#usb-dlg-vm');
        const actionBtn = dialog.querySelector('#usb-dlg-action');
        const close = () => dialog.close();

        toggleBtn.addEventListener('click', async () => {
            const vm = getSelectedVm();
            if (toggleBtn.disabled || !vm) return;

            this.selectedImg = null;
            actionBtn.disabled = true;
            actionBtn.textContent = 'Подключить';
            vmTitle.textContent = vm.vmName.split('@')[0];

            dialog.showModal();
            await this.render(list, dialog, actionBtn, vm, resolveHost);
        });

        actionBtn.addEventListener('click', async () => {
            const vm = getSelectedVm();
            if (!vm || !this.selectedImg) return;
            await this.toggleImage(dialog, actionBtn, vm, this.selectedImg, this.selectedAttached, resolveHost);
        });

        dialog.querySelector('#usb-dlg-close').addEventListener('click', close);
        dialog.querySelector('#usb-dlg-cancel').addEventListener('click', close);
        dialog.addEventListener('click', (e) => {
            if (e.target === dialog) close();
        });
    },

    async toggleImage(dialog, actionBtn, vm, img, isAttached, resolveHost) {
        const action = isAttached ? 'usb-detach' : 'usb-attach';
        const baseUrl = `http://${resolveHost(vm.host)}:${vm.consolePort}`;

        actionBtn.disabled = true;
        try {
            const params = new URLSearchParams({ action, vm: vm.vmName, arg: img });
            const r = await fetch(`${baseUrl}/control?${params}`, { cache: 'no-store' });
            if (r.ok) dialog.close();
        } finally {
            actionBtn.disabled = false;
        }
    },

    async render(container, dialog, actionBtn, vm, resolveHost) {
        container.innerHTML = '<div class="usb-empty">Загрузка списка образов...</div>';
        const baseUrl = `http://${resolveHost(vm.host)}:${vm.consolePort}`;

        try {
            const res = await fetch(`${baseUrl}/api/usb?vm=${encodeURIComponent(vm.vmName)}`, { cache: 'no-store' });
            if (!res.ok) throw new Error();
            const { images = [] } = await res.json();

            if (!images.length) {
                container.innerHTML = '<div class="usb-empty">В пуле нет образов (.img / .iso)</div>';
                return;
            }

            const selectRow = (item, rowEl) => {
                this.selectedImg = item.name;
                this.selectedAttached = item.attached;
                container.querySelectorAll('.usb-row').forEach(r => r.classList.remove('selected'));
                rowEl.classList.add('selected');

                actionBtn.disabled = false;
                actionBtn.textContent = item.attached ? 'Отключить' : 'Подключить';
            };

            container.replaceChildren(...images.map(item => {
                const row = document.createElement('div');
                row.className = 'usb-row' + (item.attached ? ' attached' : '');
                row.textContent = item.name;
                row.title = item.name;

                row.addEventListener('click', () => selectRow(item, row));
                row.addEventListener('dblclick', () => {
                    selectRow(item, row);
                    this.toggleImage(dialog, actionBtn, vm, item.name, item.attached, resolveHost);
                });

                return row;
            }));
        } catch {
            container.innerHTML = '<div class="usb-empty">Не удалось получить список USB</div>';
        }
    }
};
