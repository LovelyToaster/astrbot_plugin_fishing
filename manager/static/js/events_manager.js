document.addEventListener('DOMContentLoaded', function () {
    const eventModalEl = document.getElementById('eventModal');
    const quickFishModalEl = document.getElementById('quickFishModal');
    const achievementModalEl = document.getElementById('achievementModal');

    const eventModal = eventModalEl ? new bootstrap.Modal(eventModalEl) : null;
    const quickFishModal = quickFishModalEl ? new bootstrap.Modal(quickFishModalEl) : null;
    const achievementModal = achievementModalEl ? new bootstrap.Modal(achievementModalEl) : null;

    // 自动生成唯一活动 key 标识
    function generateAutoEventKey() {
        const now = new Date();
        const pad = (n) => String(n).padStart(2, '0');
        const rand = Math.random().toString(36).substring(2, 8);
        return `event_${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}_${rand}`;
    }

    // 辅助：格式化时间为 datetime-local 输入框格式 YYYY-MM-DDTHH:mm
    function toDatetimeLocal(val) {
        if (!val) return '';
        const cleaned = String(val).trim().replace(' ', 'T');
        return cleaned.slice(0, 16);
    }

    // ==================== 1. 节日活动新建 / 编辑 ====================
    const eventForm = document.getElementById('eventForm');
    const addEventBtn = document.getElementById('addEventBtn');

    if (addEventBtn && eventForm) {
        addEventBtn.addEventListener('click', function () {
            const titleEl = document.getElementById('eventModalTitle');
            if (titleEl) titleEl.textContent = '🏆 新建节日专属活动';
            eventForm.reset();
            const idEl = document.getElementById('ev_event_id');
            if (idEl) idEl.value = '';
            const keyEl = document.getElementById('ev_event_key');
            if (keyEl) keyEl.value = generateAutoEventKey();
            const enableEl = document.getElementById('ev_is_enabled');
            if (enableEl) enableEl.checked = true;

            const wEl = document.getElementById('ev_global_drop_weight_multiplier');
            if (wEl) wEl.value = '1.0';
            const rEl = document.getElementById('ev_rarity_boost');
            if (rEl) rEl.value = '0';
            const cEl = document.getElementById('ev_coins_multiplier');
            if (cEl) cEl.value = '1.0';

            document.querySelectorAll('.ev-global-fish-cb').forEach(cb => cb.checked = false);
            document.querySelectorAll('.ev-global-zone-cb').forEach(cb => cb.checked = false);
        });
    }

    document.querySelectorAll('.edit-event-btn').forEach(btn => {
        btn.addEventListener('click', function () {
            const ev = JSON.parse(this.dataset.eventJson || '{}');
            const titleEl = document.getElementById('eventModalTitle');
            if (titleEl) titleEl.textContent = `🏆 编辑节日活动: ${ev.name || ''}`;
            const idEl = document.getElementById('ev_event_id');
            if (idEl) idEl.value = ev.event_id || '';
            const nameEl = document.getElementById('ev_name');
            if (nameEl) nameEl.value = ev.name || '';
            const keyEl = document.getElementById('ev_event_key');
            if (keyEl) keyEl.value = ev.event_key || generateAutoEventKey();
            const enableEl = document.getElementById('ev_is_enabled');
            if (enableEl) enableEl.checked = Boolean(ev.is_enabled);

            const stEl = document.getElementById('ev_start_time');
            if (stEl) stEl.value = toDatetimeLocal(ev.start_time);
            const etEl = document.getElementById('ev_end_time');
            if (etEl) etEl.value = toDatetimeLocal(ev.end_time);

            const btEl = document.getElementById('ev_banner_text');
            if (btEl) btEl.value = ev.banner_text || '';
            const descEl = document.getElementById('ev_description');
            if (descEl) descEl.value = ev.description || '';
            const zoneEl = document.getElementById('ev_event_zone_id');
            if (zoneEl) zoneEl.value = ev.event_zone_id || '';

            const wEl = document.getElementById('ev_global_drop_weight_multiplier');
            if (wEl) wEl.value = ev.global_drop_weight_multiplier !== undefined ? ev.global_drop_weight_multiplier : 1.0;
            const rEl = document.getElementById('ev_rarity_boost');
            if (rEl) rEl.value = ev.rarity_boost !== undefined ? ev.rarity_boost : 0;
            const cEl = document.getElementById('ev_coins_multiplier');
            if (cEl) cEl.value = ev.coins_multiplier !== undefined ? ev.coins_multiplier : 1.0;

            const fishIds = new Set((ev.global_drop_fish_ids || []).map(Number));
            document.querySelectorAll('.ev-global-fish-cb').forEach(cb => {
                cb.checked = fishIds.has(Number(cb.value));
            });

            const zoneIds = new Set((ev.global_drop_zones || []).map(Number));
            document.querySelectorAll('.ev-global-zone-cb').forEach(cb => {
                cb.checked = zoneIds.has(Number(cb.value));
            });

            if (eventModal) eventModal.show();
        });
    });

    // 搜索框过滤活动鱼列表
    const fishSearchInput = document.getElementById('ev_fish_search');
    if (fishSearchInput) {
        fishSearchInput.addEventListener('input', function () {
            const kw = this.value.trim().toLowerCase();
            document.querySelectorAll('.ev-fish-item').forEach(item => {
                const text = item.dataset.search || '';
                item.style.display = (!kw || text.includes(kw)) ? '' : 'none';
            });
        });
    }

    // 提交保存活动
    if (eventForm) {
        let savingEvent = false;
        eventForm.addEventListener('submit', async function (e) {
            e.preventDefault();
            if (savingEvent) return;
            const globalFishIds = Array.from(document.querySelectorAll('.ev-global-fish-cb:checked'))
                .map(cb => Number(cb.value));
            const globalZones = Array.from(document.querySelectorAll('.ev-global-zone-cb:checked'))
                .map(cb => Number(cb.value));

            const idEl = document.getElementById('ev_event_id');
            const nameEl = document.getElementById('ev_name');
            const keyEl = document.getElementById('ev_event_key');
            const enableEl = document.getElementById('ev_is_enabled');
            const stEl = document.getElementById('ev_start_time');
            const etEl = document.getElementById('ev_end_time');
            const btEl = document.getElementById('ev_banner_text');
            const descEl = document.getElementById('ev_description');
            const zoneEl = document.getElementById('ev_event_zone_id');

            const payload = {
                event_id: idEl && idEl.value ? idEl.value : null,
                name: nameEl ? nameEl.value.trim() : '',
                event_key: keyEl && keyEl.value.trim() ? keyEl.value.trim() : generateAutoEventKey(),
                is_enabled: enableEl ? enableEl.checked : true,
                start_time: stEl && stEl.value ? stEl.value.replace('T', ' ') + ':00' : null,
                end_time: etEl && etEl.value ? etEl.value.replace('T', ' ') + ':00' : null,
                banner_text: btEl ? btEl.value.trim() : '',
                description: descEl ? descEl.value.trim() : '',
                event_zone_id: zoneEl && zoneEl.value ? zoneEl.value : null,
                global_drop_fish_ids: globalFishIds,
                global_drop_zones: globalZones,
                global_drop_weight_multiplier: parseFloat(document.getElementById('ev_global_drop_weight_multiplier')?.value || '1.0'),
                rarity_boost: parseFloat(document.getElementById('ev_rarity_boost')?.value || '0'),
                coins_multiplier: parseFloat(document.getElementById('ev_coins_multiplier')?.value || '1.0'),
            };

            savingEvent = true;
            try {
                const resp = await fetch(FESTIVAL_URLS.saveEvent, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload),
                });
                const res = await resp.json();
                if (res.success) {
                    if (res.warnings && res.warnings.length) alert(res.warnings.join('\n'));
                    window.location.reload();
                    return;
                }
                alert(res.message || '保存活动失败');
            } catch (err) {
                alert('请求出错: ' + err);
            }
            savingEvent = false;
        });
    }

    // 切换启用开关
    document.querySelectorAll('.event-toggle-switch').forEach(sw => {
        sw.addEventListener('change', async function () {
            const eventId = this.dataset.eventId;
            const isEnabled = this.checked;
            try {
                const resp = await fetch(`${FESTIVAL_URLS.toggleEventBase}${eventId}`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ is_enabled: isEnabled }),
                });
                const res = await resp.json();
                if (res.success) {
                    window.location.reload();
                } else {
                    alert(res.message || '状态更新失败');
                    this.checked = !isEnabled;
                }
            } catch (err) {
                alert('请求出错: ' + err);
                this.checked = !isEnabled;
            }
        });
    });

    // 删除活动
    document.querySelectorAll('.delete-event-btn').forEach(btn => {
        btn.addEventListener('click', async function () {
            const eventId = this.dataset.eventId;
            const eventName = this.dataset.eventName;
            if (!confirm(`确定要删除节日活动【${eventName}】吗？`)) return;
            try {
                const resp = await fetch(`${FESTIVAL_URLS.deleteEventBase}${eventId}`, { method: 'POST' });
                const res = await resp.json();
                if (res.success) {
                    window.location.reload();
                } else {
                    alert(res.message || '删除失败');
                }
            } catch (err) {
                alert('删除出错: ' + err);
            }
        });
    });

    // ==================== 2. 快速新建节日限定鱼 ====================
    const qfSellCurrency = document.getElementById('qf_sell_currency');
    if (qfSellCurrency) {
        qfSellCurrency.addEventListener('change', function () {
            const label = document.getElementById('qf_base_value_label');
            const hint = document.getElementById('qf_base_value_hint');
            if (this.value === 'premium') {
                if (label) label.innerHTML = '💎 基础高级货币价值 <span class="text-danger">*</span>';
                if (hint) hint.textContent = '卖出每条普通品质鱼可获得的高级货币数量';
            } else {
                if (label) label.innerHTML = '💰 基础金币价值 <span class="text-danger">*</span>';
                if (hint) hint.textContent = '卖出每条普通品质鱼可获得的金币数量';
            }
        });
    }

    const quickFishForm = document.getElementById('quickFishForm');
    if (quickFishForm) {
        quickFishForm.addEventListener('submit', async function (e) {
            e.preventDefault();

            const nameEl = document.getElementById('qf_name');
            const rarityEl = document.getElementById('qf_rarity');
            const qfEventEl = document.getElementById('qf_event_id');
            const sellCurEl = document.getElementById('qf_sell_currency');
            const valEl = document.getElementById('qf_base_value');
            const minWEl = document.getElementById('qf_min_weight');
            const maxWEl = document.getElementById('qf_max_weight');
            const zoneEl = document.getElementById('qf_bind_zone_id');
            const descEl = document.getElementById('qf_description');
            const isEventEl = document.getElementById('qf_is_event_only');

            const payload = {
                name: nameEl ? nameEl.value.trim() : '',
                rarity: parseInt(rarityEl?.value || '4', 10),
                event_id: qfEventEl && qfEventEl.value ? parseInt(qfEventEl.value, 10) : null,
                sell_currency: sellCurEl ? sellCurEl.value : 'coins',
                base_value: parseInt(valEl?.value || '10', 10),
                min_weight: parseInt(minWEl?.value || '100', 10),
                max_weight: parseInt(maxWEl?.value || '1000', 10),
                bind_zone_id: zoneEl && zoneEl.value ? zoneEl.value : null,
                description: descEl ? descEl.value.trim() : '',
                is_event_only: isEventEl ? isEventEl.checked : true,
            };

            try {
                const resp = await fetch(FESTIVAL_URLS.quickAddFish, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload),
                });
                const res = await resp.json();
                if (!res.success) {
                    alert(res.message || '创建失败');
                    return;
                }
                const f = res.fish;

                // 动态追加到成就模态框的目标鱼下拉列表中
                const achFishSelect = document.getElementById('ach_param_fish_id');
                if (achFishSelect && f) {
                    const opt = document.createElement('option');
                    opt.value = f.fish_id;
                    opt.textContent = `#${f.fish_id} ${f.name} (${'★'.repeat(f.rarity || 1)}${f.sell_currency === 'premium' ? ' · 💎高级货币' : ''})`;
                    achFishSelect.prepend(opt);
                    achFishSelect.value = f.fish_id;
                }

                alert([res.message || '新建限定鱼成功！', res.warning].filter(Boolean).join('\n'));
                quickFishForm.reset();
                if (isEventEl) isEventEl.checked = true;

                if (quickFishModal) quickFishModal.hide();
            } catch (err) {
                alert('创建鱼类请求出错: ' + err);
            }
        });
    }

    // ==================== 3. 节日专属成就管理 ====================
    const achConditionType = document.getElementById('ach_condition_type');
    const achTargetLabel = document.getElementById('ach_target_label');
    const paramFishBox = document.getElementById('ach_param_fish_box');
    const paramEventBox = document.getElementById('ach_param_event_box');
    const paramZoneBox = document.getElementById('ach_param_zone_box');

    function updateAchConditionFields() {
        if (!achConditionType) return;
        const ctype = achConditionType.value;
        const targetInput = document.getElementById('ach_target_value');
        const collectAll = ctype === 'collect_event_all_fish' || ctype === 'collect_event_tag_all';
        if (targetInput) targetInput.hidden = collectAll;

        if (paramFishBox) paramFishBox.classList.add('d-none');
        if (paramEventBox) paramEventBox.classList.add('d-none');
        if (paramZoneBox) paramZoneBox.classList.add('d-none');

        if (ctype === 'catch_specific_fish') {
            if (paramFishBox) paramFishBox.classList.remove('d-none');
            if (achTargetLabel) achTargetLabel.innerHTML = '累计钓获条数 <span class="text-danger">*</span>';
        } else if (ctype === 'catch_event_fish_count' || ctype === 'catch_event_tag_count') {
            if (paramEventBox) paramEventBox.classList.remove('d-none');
            if (achTargetLabel) achTargetLabel.innerHTML = '累计钓获条数 <span class="text-danger">*</span>';
        } else if (ctype === 'collect_event_all_fish' || ctype === 'collect_event_tag_all') {
            if (paramEventBox) paramEventBox.classList.remove('d-none');
            if (achTargetLabel) achTargetLabel.textContent = '目标：活动鱼全部收集后自动完成';
        } else if (ctype === 'event_zone_fish_count') {
            if (paramZoneBox) paramZoneBox.classList.remove('d-none');
            if (achTargetLabel) achTargetLabel.innerHTML = '在该专属海域累计出竿次数 <span class="text-danger">*</span>';
        } else if (ctype === 'sell_event_fish_premium') {
            if (paramEventBox) paramEventBox.classList.remove('d-none');
            if (achTargetLabel) achTargetLabel.innerHTML = '累计卖出获得【高级货币】总额 <span class="text-danger">*</span>';
        } else if (ctype === 'sell_event_fish_coins') {
            if (paramEventBox) paramEventBox.classList.remove('d-none');
            if (achTargetLabel) achTargetLabel.innerHTML = '累计卖出获得【金币】总额 <span class="text-danger">*</span>';
        }
    }

    if (achConditionType) {
        achConditionType.addEventListener('change', updateAchConditionFields);
        updateAchConditionFields();
    }

    const achievementForm = document.getElementById('achievementForm');
    const addAchBtn = document.getElementById('addAchBtn');

    if (addAchBtn && achievementForm) {
        addAchBtn.addEventListener('click', function () {
            const titleEl = document.getElementById('achievementModalTitle');
            if (titleEl) titleEl.textContent = '🏆 新建节日专属成就';
            achievementForm.reset();

            const achIdEl = document.getElementById('ach_achievement_id');
            if (achIdEl) achIdEl.value = '';
            const iconEl = document.getElementById('ach_icon');
            if (iconEl) iconEl.value = '🏆';
            const valEl = document.getElementById('ach_target_value');
            if (valEl) valEl.value = '10';
            const premEl = document.getElementById('ach_reward_premium');
            if (premEl) premEl.value = '10';
            const coinsEl = document.getElementById('ach_reward_coins');
            if (coinsEl) coinsEl.value = '0';
            const duringEl = document.getElementById('ach_only_during_event');
            if (duringEl) duringEl.checked = true;
            const hideEl = document.getElementById('ach_is_hidden');
            if (hideEl) hideEl.checked = false;
            const enableEl = document.getElementById('ach_is_enabled');
            if (enableEl) enableEl.checked = true;

            updateAchConditionFields();
        });
    }

    // 从活动列表快捷打开新建成就
    document.querySelectorAll('.add-ach-for-event-btn').forEach(btn => {
        btn.addEventListener('click', function () {
            if (addAchBtn) addAchBtn.click();
            const eventId = this.dataset.eventId;
            const eventName = this.dataset.eventName;
            const evEl = document.getElementById('ach_event_id');
            if (evEl) evEl.value = eventId || '';
            const titleEl = document.getElementById('achievementModalTitle');
            if (titleEl) titleEl.textContent = `🏆 为【${eventName || ''}】添加专属成就`;
            if (achievementModal) achievementModal.show();
        });
    });

    // 从活动列表查看其专属成就
    document.querySelectorAll('.view-event-achs-btn').forEach(btn => {
        btn.addEventListener('click', function () {
            const eventId = this.dataset.eventId;
            const achTabBtn = document.getElementById('achievements-tab-btn');
            if (achTabBtn) achTabBtn.click();
            document.querySelectorAll('.festival-ach-row').forEach(row => {
                const rowEventId = row.dataset.eventId;
                row.style.display = (!eventId || rowEventId === eventId) ? '' : 'none';
            });
        });
    });

    // 编辑成就
    document.querySelectorAll('.edit-ach-btn').forEach(btn => {
        btn.addEventListener('click', function () {
            const ach = JSON.parse(this.dataset.achJson || '{}');
            const titleEl = document.getElementById('achievementModalTitle');
            if (titleEl) titleEl.textContent = `🏆 编辑节日成就: ${ach.name || ''}`;

            const achIdEl = document.getElementById('ach_achievement_id');
            if (achIdEl) achIdEl.value = ach.achievement_id || '';
            const evEl = document.getElementById('ach_event_id');
            if (evEl) evEl.value = ach.event_id || '';
            const nameEl = document.getElementById('ach_name');
            if (nameEl) nameEl.value = ach.name || '';
            const iconEl = document.getElementById('ach_icon');
            // 原汁原味展示用户保存的图标，只在为空时回退默认值 🏆
            if (iconEl) iconEl.value = (ach.icon !== undefined && ach.icon !== null && ach.icon !== '') ? ach.icon : '🏆';
            const descEl = document.getElementById('ach_description');
            if (descEl) descEl.value = ach.description || '';
            const typeEl = document.getElementById('ach_condition_type');
            if (typeEl) typeEl.value = ach.condition_type || 'catch_specific_fish';

            const params = ach.condition_params || {};
            const fishParamEl = document.getElementById('ach_param_fish_id');
            if (fishParamEl && params.fish_id) fishParamEl.value = params.fish_id;

            const evParamEl = document.getElementById('ach_param_event_id');
            if (evParamEl && (params.event_id || ach.event_id)) {
                evParamEl.value = params.event_id || ach.event_id;
            }

            const zoneParamEl = document.getElementById('ach_param_zone_id');
            if (zoneParamEl && params.zone_id) zoneParamEl.value = params.zone_id;

            const valEl = document.getElementById('ach_target_value');
            if (valEl) valEl.value = ach.target_value || 1;
            const premEl = document.getElementById('ach_reward_premium');
            if (premEl) premEl.value = ach.reward_premium || 0;
            const coinsEl = document.getElementById('ach_reward_coins');
            if (coinsEl) coinsEl.value = ach.reward_coins || 0;
            const titleRewardEl = document.getElementById('ach_reward_title');
            if (titleRewardEl) titleRewardEl.value = ach.reward_title || '';

            const duringEl = document.getElementById('ach_only_during_event');
            if (duringEl) duringEl.checked = Boolean(ach.only_during_event);
            const hideEl = document.getElementById('ach_is_hidden');
            if (hideEl) hideEl.checked = Boolean(ach.is_hidden);
            const enableEl = document.getElementById('ach_is_enabled');
            if (enableEl) enableEl.checked = Boolean(ach.is_enabled);

            updateAchConditionFields();
            if (achievementModal) achievementModal.show();
        });
    });

    // 保存节日成就
    if (achievementForm) {
        achievementForm.addEventListener('submit', async function (e) {
            e.preventDefault();
            const ctypeEl = document.getElementById('ach_condition_type');
            const ctype = ctypeEl ? ctypeEl.value : 'catch_specific_fish';

            const conditionParams = {};
            if (ctype === 'catch_specific_fish') {
                const fid = parseInt(document.getElementById('ach_param_fish_id')?.value || '0', 10);
                if (fid) conditionParams.fish_id = fid;
            } else if (['catch_event_fish_count', 'catch_event_tag_count', 'collect_event_all_fish', 'collect_event_tag_all', 'sell_event_fish_coins', 'sell_event_fish_premium'].includes(ctype)) {
                const targetEv = document.getElementById('ach_param_event_id')?.value;
                if (targetEv) {
                    conditionParams.event_id = parseInt(targetEv, 10);
                } else {
                    const mainEv = document.getElementById('ach_event_id')?.value;
                    if (mainEv) conditionParams.event_id = parseInt(mainEv, 10);
                }
            } else if (ctype === 'event_zone_fish_count') {
                const zid = parseInt(document.getElementById('ach_param_zone_id')?.value || '0', 10);
                if (zid) conditionParams.zone_id = zid;
            }

            const iconVal = document.getElementById('ach_icon')?.value.trim();
            const payload = {
                achievement_id: document.getElementById('ach_achievement_id')?.value || null,
                event_id: document.getElementById('ach_event_id')?.value || null,
                name: document.getElementById('ach_name')?.value.trim() || '',
                description: document.getElementById('ach_description')?.value.trim() || '',
                icon: iconVal || '🏆', // 仅留空时使用默认值 🏆，用户自填内容完整保留
                category: '节日',
                condition_type: ctype,
                condition_params: conditionParams,
                target_value: parseInt(document.getElementById('ach_target_value')?.value || '1', 10),
                reward_premium: parseInt(document.getElementById('ach_reward_premium')?.value || '0', 10),
                reward_coins: parseInt(document.getElementById('ach_reward_coins')?.value || '0', 10),
                reward_title: document.getElementById('ach_reward_title')?.value.trim() || null,
                only_during_event: document.getElementById('ach_only_during_event')?.checked ?? true,
                is_hidden: document.getElementById('ach_is_hidden')?.checked ?? false,
                is_enabled: document.getElementById('ach_is_enabled')?.checked ?? true,
            };

            try {
                const resp = await fetch(FESTIVAL_URLS.saveAchievement, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload),
                });
                const res = await resp.json();
                if (res.success) {
                    window.location.reload();
                } else {
                    alert(res.message || '保存成就失败');
                }
            } catch (err) {
                alert('请求出错: ' + err);
            }
        });
    }

    // 删除节日成就
    document.querySelectorAll('.delete-ach-btn').forEach(btn => {
        btn.addEventListener('click', async function () {
            const achId = this.dataset.achId;
            const achName = this.dataset.achName;
            if (!confirm(`确定要删除节日成就【${achName} (#${achId})】吗？`)) return;
            try {
                const resp = await fetch(`${FESTIVAL_URLS.deleteAchievementBase}${achId}`, { method: 'POST' });
                const res = await resp.json();
                if (res.success) {
                    window.location.reload();
                } else {
                    alert(res.message || '删除成就失败');
                }
            } catch (err) {
                alert('删除出错: ' + err);
            }
        });
    });
});
