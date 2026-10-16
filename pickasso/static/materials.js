/** Working materials and immutable label objects share one compact navigator. */
export class MaterialObjects {
  constructor(options) {
    Object.assign(this, options);
    this.snapshots = [];
    this.listProjectId = null;
    this.refreshEpoch = 0;
    this.loading = false;
  }

  async refresh() {
    const id = this.state.project?.id;
    const epoch = ++this.refreshEpoch;
    if (this.listProjectId !== id) this.snapshots = [];
    this.listProjectId = id;
    this.loading = !!id;
    this.renderObjects();
    if (!id) return;
    try {
      const snapshots = await this.api(`/projects/${id}/snapshots`);
      if (epoch !== this.refreshEpoch || this.state.project?.id !== id) return;
      this.snapshots = snapshots;
      const current = this.state.snapshot;
      if (current && !snapshots.some(snapshot => snapshot.id === current.id)) await this.chooseSnapshot(null);
    } catch (error) {
      if (epoch === this.refreshEpoch && this.state.project?.id === id) this.toast(error.message, true);
    } finally {
      if (epoch === this.refreshEpoch) {
        this.loading = false;
        this.renderObjects();
      }
    }
  }

  render() {
    const target = document.querySelector('#layers');
    if (!target) return;
    const state = this.state, project = state.project;
    if (!project) {
      target.innerHTML = '<p class="dataset-empty">Import a volume to create materials.</p>';
      this.renderObjects();
      return;
    }
    const frozen = !!state.snapshot, labels = state.snapshot?.labels || project.labels;
    const disabled = frozen || state.busy;
    const escape = this.escape, icon = this.icon;
    const visible = (label, axis) => label['visible' + axis] ?? label.visible ?? true;
    target.innerHTML = `<div class="layer-row ${state.source ? '' : 'off'}"><span class="layer-swatch" style="background:#99aabd"></span><span class="label-name">Source volume</span><button class="icon-button" data-material-source title="${state.source ? 'Hide' : 'Show'} source volume" aria-label="${state.source ? 'Hide' : 'Show'} source volume">${icon(state.source ? 'eye' : 'eyeoff')}</button></div>
      <div class="material-column-head" style="display:grid;grid-template-columns:minmax(0,1fr) 24px 24px 24px 20px;gap:3px;margin:8px 17px 3px;font-size:9px;color:var(--muted)"><span>${frozen ? 'SNAPSHOT MATERIALS' : 'MATERIALS'}</span><span title="Visible in 2D slices">2D</span><span title="Visible in 3D">3D</span><span title="Protect assigned voxels">${icon('lock')}</span><span></span></div>
      ${labels.map(label => `<div class="layer-row material-row ${!frozen && label.id === state.label ? 'active' : ''}" style="display:grid;grid-template-columns:minmax(0,1fr) 24px 24px 24px 20px;gap:3px" data-material-row="${label.id}">
        <button class="material-name label-name" data-material-name="${label.id}" title="${escape(label.name)}${frozen ? ' · snapshot' : label.locked ? ' · locked' : ''}" ${frozen ? 'disabled' : ''} style="display:flex;align-items:center;gap:7px;padding:0;text-align:left;min-width:0"><span class="layer-swatch" style="background:${escape(label.color)};flex-shrink:0"></span><span style="overflow:hidden;text-overflow:ellipsis">${escape(label.name)}</span></button>
        ${['2d', '3d'].map(axis => `<input type="checkbox" data-material-visibility="${axis}" data-material-id="${label.id}" style="width:13px;height:13px;margin:0" aria-label="Show ${escape(label.name)} in ${axis.toUpperCase()}" ${visible(label, axis) ? 'checked' : ''} ${disabled ? 'disabled' : ''}>`).join('')}
        <button class="icon-button" data-material-lock="${label.id}" title="${label.locked ? 'Unlock' : 'Lock'} ${escape(label.name)}" aria-label="${label.locked ? 'Unlock' : 'Lock'} ${escape(label.name)}" aria-pressed="${!!label.locked}" ${disabled ? 'disabled' : ''}>${icon(label.locked ? 'lock' : 'unlock')}</button>
        <button class="icon-button" data-material-menu="${label.id}" title="Material actions" aria-label="Actions for ${escape(label.name)}" ${disabled ? 'disabled' : ''}>⋯</button>
      </div>`).join('')}
      <div class="layer-row ${state.showPicks ? '' : 'off'}"><span style="color:var(--accent)">${icon('target')}</span><span class="label-name">${frozen ? 'Working picks' : 'Picks'}</span><span class="layer-count">${project.picks.length}</span><button class="icon-button" data-material-picks title="${state.showPicks ? 'Hide' : 'Show'} picks" aria-label="${state.showPicks ? 'Hide' : 'Show'} picks">${icon(state.showPicks ? 'eye' : 'eyeoff')}</button></div>`;
    target.querySelector('[data-material-source]').onclick = () => { state.source = !state.source; this.render(); this.drawAll(); };
    target.querySelector('[data-material-picks]').onclick = () => { state.showPicks = !state.showPicks; this.render(); this.drawAll(); if (['3d', 'quad'].includes(state.layout)) this.load3D?.(); };
    target.querySelectorAll('[data-material-name]').forEach(button => {
      button.onclick = () => { state.label = Number(button.dataset.materialName); this.render(); this.renderInspector(); this.drawAll(); this.onActiveLabel?.(); };
      button.ondblclick = () => this.labelDialog(Number(button.dataset.materialName));
    });
    target.querySelectorAll('[data-material-visibility]').forEach(input => {
      input.onchange = () => {
        const axis = input.dataset.materialVisibility;
        this.run(() => this.changeLabel(Number(input.dataset.materialId), axis === '2d' ? {visible2d: input.checked, visible: input.checked} : {visible3d: input.checked}));
      };
    });
    target.querySelectorAll('[data-material-lock]').forEach(button => {
      button.onclick = () => {
        const id = Number(button.dataset.materialLock), label = this.state.project.labels.find(item => item.id === id);
        this.run(() => this.changeLabel(id, {locked: !label.locked}));
      };
    });
    target.querySelectorAll('[data-material-menu]').forEach(button => { button.onclick = () => this.actions(Number(button.dataset.materialMenu)); });
    this.renderObjects();
  }

  renderObjects() {
    const target = document.querySelector('#project-objects');
    if (!target) return;
    const project = this.state.project, current = this.state.snapshot, escape = this.escape;
    if (!project) { target.innerHTML = '<p class="dataset-empty">Working labels and saved snapshots</p>'; return; }
    if (this.listProjectId !== project.id) { this.refresh(); return; }
    const snapshots = this.snapshots.slice();
    if (current && !snapshots.some(snapshot => snapshot.id === current.id)) snapshots.unshift(current);
    target.innerHTML = `<div class="label-object-controls" style="padding:0 14px 10px">
      <label for="material-object-select" class="control-label" style="display:block;margin-bottom:6px">Label object</label>
      <div style="display:flex;gap:5px"><select id="material-object-select" aria-label="Displayed label object" style="min-width:0;flex:1"><option value="">Working labels</option>${snapshots.map(snapshot => `<option value="${snapshot.id}" ${snapshot.id === current?.id ? 'selected' : ''}>${escape(snapshot.name)}</option>`).join('')}</select><button class="icon-button" data-snapshot-save title="Save working labels as a snapshot" aria-label="Save working labels as a snapshot" ${current || this.state.busy ? 'disabled' : ''}>${this.icon('plus')}</button></div>
      ${current ? `<div class="snapshot-readonly" role="status" style="margin-top:8px;padding:8px;border:1px solid var(--line);border-radius:4px;font-size:10px"><strong>Snapshot · read only</strong><div class="muted" style="margin-top:4px">Saved revision ${current.source_revision}. Current picks and measurements remain visible.</div><div style="display:flex;gap:8px;margin-top:8px"><button class="text-button" data-snapshot-restore ${this.state.busy ? 'disabled' : ''}>Restore…</button><button class="text-button" data-snapshot-remove ${this.state.busy ? 'disabled' : ''}>Remove…</button><button class="text-button" data-snapshot-working>Working</button></div></div>` : `<p class="control-hint" style="margin:6px 0 0">${this.loading ? 'Loading snapshots…' : `${snapshots.length} saved snapshot${snapshots.length === 1 ? '' : 's'}`}</p>`}
    </div>`;
    target.querySelector('#material-object-select').onchange = event => {
      const snapshot = this.snapshots.find(item => item.id === event.target.value) || null;
      this.run(() => this.chooseSnapshot(snapshot));
    };
    target.querySelector('[data-snapshot-save]').onclick = () => this.saveDialog();
    target.querySelector('[data-snapshot-working]')?.addEventListener('click', () => this.run(() => this.chooseSnapshot(null)));
    target.querySelector('[data-snapshot-restore]')?.addEventListener('click', () => this.restoreDialog(current));
    target.querySelector('[data-snapshot-remove]')?.addEventListener('click', () => this.removeDialog(current));
  }

  async chooseSnapshot(snapshot) {
    this.state.snapshot = snapshot;
    this.render();
    await this.onSnapshot?.(snapshot);
  }

  assertProject(id, allowSnapshot = false) {
    if (this.state.project?.id !== id) throw new Error('The active dataset changed. Open this action again.');
    if (!allowSnapshot && this.state.snapshot) throw new Error('Choose Working labels before editing materials.');
    if (this.state.busy) throw new Error('Wait for the current edit to finish.');
  }

  async run(callback) {
    try { await callback(); } catch (error) { this.toast(error.message, true); }
  }

  async changeLabel(id, patch) {
    const project = this.state.project;
    this.assertProject(project.id);
    try {
      return await this.mutate('update', {labels: project.labels.map(label => label.id === id ? {...label, ...patch} : label)});
    } finally { this.render(); }
  }

  actions(id) {
    const project = this.state.project, label = project?.labels.find(item => item.id === id);
    if (!label || this.state.snapshot) return;
    const body = `<div class="material-action-list" style="display:grid;grid-template-columns:1fr 1fr;gap:8px"><button class="button secondary" data-material-command="locate">${this.icon('target')} Locate in volume</button><button class="button secondary" data-material-command="select">Select voxels</button><button class="button secondary" data-material-command="edit">Edit material…</button><button class="button secondary" data-material-command="merge" ${label.locked ? 'disabled' : ''}>Merge materials…</button><button class="button danger" data-material-command="clear" ${label.locked ? 'disabled' : ''}>Clear voxels…</button></div><label for="material-opacity" style="margin-top:18px">3D opacity · percent</label><input type="number" id="material-opacity" min="0" max="100" step="any" value="${(label.opacity3d ?? 1) * 100}"><p class="control-hint">Per-material opacity multiplies the overall surface opacity. Locked materials protect voxel assignments.</p>`;
    const dialog = this.modal(this.escape(label.name), 'Material properties and operations', body, '<button class="button subtle left" data-material-close>Close</button><button class="button primary" data-material-opacity-save>Apply opacity</button>');
    dialog.querySelector('[data-material-close]').onclick = this.closeModal;
    const opacity = dialog.querySelector('#material-opacity'), original = opacity.value;
    dialog.querySelector('[data-material-opacity-save]').onclick = event => this.modalAction(event.currentTarget, async () => {
      this.assertProject(project.id);
      const value = opacity.value === original ? label.opacity3d ?? 1 : Number(opacity.value) / 100;
      if (opacity.value === '' || !Number.isFinite(value) || value < 0 || value > 1) throw new Error('Enter an opacity between 0 and 100.');
      if (await this.changeLabel(id, {opacity3d: value})) this.closeModal();
    });
    dialog.querySelectorAll('[data-material-command]').forEach(button => { button.onclick = () => this.run(async () => {
      this.assertProject(project.id);
      const command = button.dataset.materialCommand;
      if (command === 'edit') return this.labelDialog(id);
      if (command === 'merge') return this.mergeDialog(id);
      if (command === 'clear') return this.clearDialog(id);
      if (command === 'select') { this.closeModal(); return this.onSelectLabel?.(id); }
      button.disabled = true;
      try {
        const location = await this.api(`/projects/${project.id}/locate?label_id=${id}`);
        this.assertProject(project.id);
        if (!location.position) throw new Error('This material has no assigned voxels.');
        this.closeModal();
        this.selectPoint(location.position);
        this.toast(`${label.name}: ${location.count.toLocaleString()} voxels`);
      } finally { button.disabled = false; }
    }); });
  }

  mergeDialog(id) {
    const project = this.state.project, available = project.labels.filter(label => !label.locked), escape = this.escape;
    if (available.length < 2) { this.toast('At least two unlocked materials are needed to merge.'); return; }
    const target = available.find(label => label.id !== id).id;
    const dialog = this.modal('Merge materials', 'Combine assignments and class definitions.', `<label for="material-merge-target">Destination material</label><select id="material-merge-target">${available.map(label => `<option value="${label.id}" ${label.id === target ? 'selected' : ''}>${escape(label.name)}</option>`).join('')}</select><label style="margin-top:14px">Materials to merge</label><div style="max-height:200px;overflow:auto">${available.map(label => `<label class="switch-row">${escape(label.name)}<input type="checkbox" data-material-merge-source="${label.id}" ${label.id === id ? 'checked' : ''}></label>`).join('')}</div><div class="modal-notice">Source voxels and picks move to the destination class. Source definitions are removed. Locked classes are excluded. This creates one undo step.</div>`, '<button class="button subtle left" data-material-close>Cancel</button><button class="button primary" data-material-merge-confirm>Merge materials</button>');
    dialog.querySelector('[data-material-close]').onclick = this.closeModal;
    const destination = dialog.querySelector('#material-merge-target');
    const sync = () => dialog.querySelectorAll('[data-material-merge-source]').forEach(input => {
      input.disabled = Number(input.dataset.materialMergeSource) === Number(destination.value);
      if (input.disabled) input.checked = false;
    });
    destination.onchange = sync;
    sync();
    dialog.querySelector('[data-material-merge-confirm]').onclick = event => this.modalAction(event.currentTarget, async () => {
      this.assertProject(project.id);
      const sources = [...dialog.querySelectorAll('[data-material-merge-source]:checked')].map(input => Number(input.dataset.materialMergeSource));
      if (!sources.length) throw new Error('Choose at least one source material.');
      if (await this.mutate('materials/merge', {source_ids: sources, target_id: Number(destination.value)}, 'Materials merged')) this.closeModal();
    });
  }

  clearDialog(id) {
    const project = this.state.project, label = project.labels.find(item => item.id === id), axis = this.state.axis;
    const index = this.state.slices[axis], count = project.shape[{z: 0, y: 1, x: 2}[axis]];
    const dialog = this.modal('Clear material voxels?', this.escape(label.name), `<label for="material-clear-scope">Scope · ${axis.toUpperCase()} slices</label><select id="material-clear-scope"><option value="slice">Current slice (${index + 1})</option><option value="range">Slice range</option><option value="volume">Entire volume</option></select><div class="row hidden" data-material-clear-range style="margin-top:12px"><div><label for="material-clear-first">First slice</label><input type="number" id="material-clear-first" min="1" max="${count}" step="1" value="${index + 1}"></div><div><label for="material-clear-last">Last slice</label><input type="number" id="material-clear-last" min="1" max="${count}" step="1" value="${index + 1}"></div></div><div class="modal-notice">Only this material's voxels in the chosen scope are cleared. Its definition and picks remain. This creates one undo step.</div>`, '<button class="button subtle left" data-material-close>Cancel</button><button class="button danger" data-material-clear-confirm>Clear voxels</button>');
    dialog.querySelector('[data-material-close]').onclick = this.closeModal;
    const scope = dialog.querySelector('#material-clear-scope');
    scope.onchange = () => dialog.querySelector('[data-material-clear-range]').classList.toggle('hidden', scope.value !== 'range');
    dialog.querySelector('[data-material-clear-confirm]').onclick = event => this.modalAction(event.currentTarget, async () => {
      this.assertProject(project.id);
      const data = {label_id: id, scope: scope.value, axis, index};
      if (scope.value === 'range') {
        data.first = Number(dialog.querySelector('#material-clear-first').value) - 1;
        data.last = Number(dialog.querySelector('#material-clear-last').value) - 1;
        if (![data.first, data.last].every(Number.isInteger) || data.first < 0 || data.last >= count || data.first > data.last) throw new Error(`Choose an ordered range between 1 and ${count}.`);
      }
      if (await this.mutate('materials/clear', data, 'Material voxels cleared')) this.closeModal();
    });
  }

  saveDialog() {
    const project = this.state.project;
    if (!project || this.state.snapshot) return;
    const dialog = this.modal('Save label snapshot', 'Preserve working materials and their voxel assignments.', `<label for="material-snapshot-name">Snapshot name</label><input id="material-snapshot-name" maxlength="120" value="Snapshot ${this.snapshots.length + 1}"><div class="modal-notice">Snapshots are immutable and remain available after further edits or undo. Each snapshot needs a full label volume on disk.</div>`, '<button class="button subtle left" data-material-close>Cancel</button><button class="button primary" data-snapshot-save-confirm>Save snapshot</button>');
    dialog.querySelector('[data-material-close]').onclick = this.closeModal;
    dialog.querySelector('[data-snapshot-save-confirm]').onclick = event => this.modalAction(event.currentTarget, async () => {
      this.assertProject(project.id);
      const name = dialog.querySelector('#material-snapshot-name').value.trim();
      if (!name) throw new Error('Give this snapshot a name.');
      await this.api(`/projects/${project.id}/snapshots`, {name});
      if (this.state.project?.id !== project.id) return;
      this.closeModal();
      await this.refresh();
      this.toast('Label snapshot saved');
    });
  }

  restoreDialog(snapshot) {
    const project = this.state.project;
    const dialog = this.modal('Restore label snapshot?', this.escape(snapshot.name), '<p class="modal-notice">Replace working voxel assignments and material definitions with this snapshot. Current picks, measurements, and calibration are kept. Restore is rejected if a current pick references an absent class or a locked material would change. This creates one undo step.</p>', '<button class="button subtle left" data-material-close>Keep working labels</button><button class="button primary" data-snapshot-restore-confirm>Restore working labels</button>');
    dialog.querySelector('[data-material-close]').onclick = this.closeModal;
    dialog.querySelector('[data-snapshot-restore-confirm]').onclick = event => this.modalAction(event.currentTarget, async () => {
      this.assertProject(project.id, true);
      const result = await this.mutate('snapshots/restore', {snapshot_id: snapshot.id}, 'Snapshot restored');
      if (result && this.state.project?.id === project.id) {
        this.closeModal();
        await this.chooseSnapshot(null);
      }
    });
  }

  removeDialog(snapshot) {
    const project = this.state.project;
    const dialog = this.modal('Remove label snapshot?', this.escape(snapshot.name), '<p class="modal-notice">Permanently remove this saved label object. Working labels are kept. Snapshot removal cannot be undone; export a portable project first if you need an archive.</p>', '<button class="button subtle left" data-material-close>Keep snapshot</button><button class="button danger" data-snapshot-remove-confirm>Remove snapshot</button>');
    dialog.querySelector('[data-material-close]').onclick = this.closeModal;
    dialog.querySelector('[data-snapshot-remove-confirm]').onclick = event => this.modalAction(event.currentTarget, async () => {
      this.assertProject(project.id, true);
      await this.api(`/projects/${project.id}/snapshots/remove`, {snapshot_id: snapshot.id});
      if (this.state.project?.id !== project.id) return;
      this.closeModal();
      if (this.state.snapshot?.id === snapshot.id) await this.chooseSnapshot(null);
      await this.refresh();
      this.toast('Label snapshot removed');
    });
  }
}
