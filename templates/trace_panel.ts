export interface TracePanelOptions {
  app: any;
  esc: (raw: unknown) => string;
  toolName: string;
  nodeLabel: string;
  onAskSpan: (prompt: string) => Promise<void>;
}

export interface TracePanelController {
  bindEvents(): void;
  load(forceFull?: boolean): Promise<void>;
  rerender(): void;
}

function el(id: string): HTMLElement {
  return document.getElementById(id) as HTMLElement;
}

function fmtMs(ms: unknown): string {
  const n = Number(ms);
  if (!Number.isFinite(n) || ms === null || ms === undefined) return '—';
  if (n < 1000) return `${Math.round(n)}ms`;
  return `${(n / 1000).toFixed(1)}s`;
}

function fmtTokens(n: unknown): string {
  const v = Number(n || 0);
  if (v >= 1000000) return `${(v / 1000000).toFixed(1)}M`;
  if (v >= 1000) return `${(v / 1000).toFixed(1)}k`;
  return String(v);
}

export function createTracePanelController(opts: TracePanelOptions): TracePanelController {
  const { app, esc, toolName, nodeLabel, onAskSpan } = opts;

  let currentTrace: any = null;
  let cachedSessions: any[] | null = null;
  let cachedPeriodRoi: any = null;
  let traceConversationId = '__auto__';
  let traceFollowLive = true;
  let traceDomainOnly = false;
  let roiWindow: 'session' | '1' | '7' | '30' = 'session';
  let traceCatFilter = 'all';
  let selectedSpanId = '';
  const expandedSubagents = new Set<string>();
  let traceBusy = false;
  let pollTickCount = 0;

  function renderTraceInspector(span: any, turn: any): void {
    if (!span) {
      el('traceInspTitle').textContent = '点击上方任意调用条查看入参、返回摘要与耗时';
      el('traceInspMeta').textContent = '支持展开子代理嵌套调用树、查看脱敏参数与 Turn 思考摘要。';
      el('traceInspBody').classList.add('hidden');
      el('btnAskTraceSpan').classList.add('hidden');
      return;
    }
    const stLabel: Record<string, string> = { done: '完成', running: '运行中', error: '异常', unknown: '未知' };
    el('traceInspTitle').textContent = `${span.title || span.tool} · ${stLabel[span.status] || span.status}`;
    const exitPart = span.exit_code !== null && span.exit_code !== undefined ? ` · exit=${span.exit_code}` : '';
    const nodePart = span.mapped_node_id ? ` · ${nodeLabel}: ${span.mapped_node_id}` : '';
    el('traceInspMeta').textContent = `工具: ${span.tool} · 轮次 Turn ${turn?.turn_no ?? span.turn_no} · 耗时 ${fmtMs(span.duration_ms)}${exitPart}${nodePart} · 来源: ${span.source || 'transcript'}`;
    el('traceInspArgs').textContent = span.args_summary || '（无参数）';
    el('traceInspResult').textContent = span.result_preview || '（无输出摘要）';
    const thinkTxt = String(turn?.thinking || '').trim();
    el('traceInspThinkWrap').classList.toggle('hidden', !thinkTxt);
    el('traceInspThinking').textContent = thinkTxt;
    el('traceInspBody').classList.remove('hidden');
    el('btnAskTraceSpan').classList.remove('hidden');
    el('btnAskTraceSpan').onclick = () => {
      void onAskSpan(
        `请解释本次调用「${span.title || span.tool}」（tool=${span.tool}, status=${span.status}）的执行逻辑与结果：${span.args_summary || ''}`
      );
    };
  }

  function renderAgentRoi(trace: any): void {
    const isPeriod = roiWindow !== 'session';
    const sum = trace?.summary || {};
    const roi = trace?.roi || {};
    const proi = trace?.period_roi || cachedPeriodRoi || {};
    const models: any[] = isPeriod ? proi.models || [] : roi.models || [];

    if (!isPeriod) {
      const delivs: string[] = roi.deliverables || [];
      const delivBadge = delivs.length
        ? delivs.slice(0, 4).map((d) => `<span class="trace-badge">${esc(d)}</span>`).join(' ')
        : '<span class="muted">本会话为探索/问答或尚未产出正式文档</span>';
      const perDelivStr = roi.tokens_per_deliverable ? fmtTokens(roi.tokens_per_deliverable) : '—';
      const errCnt = Number(sum.error_count ?? 0);
      el('traceRoiSummary').innerHTML = `
        <div class="roi-panel">
          <div class="roi-panel-title">资源投入（含子代理穿透）</div>
          <div class="roi-metrics">
            <div><div class="roi-stat-val">${esc(fmtTokens(roi.total_input_tokens))}</div><div class="roi-stat-lbl">新增输入 Tokens</div></div>
            <div><div class="roi-stat-val">${esc(fmtTokens(roi.total_cache_read_tokens))} (${esc(roi.cache_hit_pct ?? 0)}%)</div><div class="roi-stat-lbl">缓存命中</div></div>
            <div><div class="roi-stat-val">${esc(fmtTokens(roi.total_output_tokens))}</div><div class="roi-stat-lbl">模型输出 Tokens</div></div>
            <div><div class="roi-stat-val">${esc(fmtMs(roi.tool_duration_ms))} / ${esc(fmtMs(roi.wall_duration_ms))}</div><div class="roi-stat-lbl">工具执行 / 端到端</div></div>
          </div>
        </div>
        <div class="roi-panel">
          <div class="roi-panel-title">有效产出与执行效率</div>
          <div class="roi-metrics">
            <div><div class="roi-stat-val">${esc(roi.deliverable_count ?? 0)} 份</div><div class="roi-stat-lbl">业务产出文档</div></div>
            <div><div class="roi-stat-val">${esc(roi.tool_success_rate_pct ?? 100)}% (${esc(errCnt)} 异常)</div><div class="roi-stat-lbl">工具成功率 / 异常</div></div>
            <div><div class="roi-stat-val">${esc(sum.turn_count ?? 0)}轮 · ${esc(sum.tool_count ?? 0)}次 · ${esc(sum.subagent_count ?? 0)}子代理</div><div class="roi-stat-lbl">执行规模</div></div>
            <div><div class="roi-stat-val">${esc(perDelivStr)} · ${esc(models.length)} 种</div><div class="roi-stat-lbl">单产出 Tokens / 模型数</div></div>
          </div>
          <div class="chips-wrap" style="margin-top:2px;">${delivBadge}</div>
        </div>`;
    } else {
      const labelMap: Record<string, string> = { '1': '今日', '7': '近 7 天', '30': '近 30 天' };
      el('traceRoiSummary').innerHTML = `
        <div class="roi-panel">
          <div class="roi-panel-title">${esc(labelMap[roiWindow] || '周期')}资源投入汇总</div>
          <div class="roi-metrics">
            <div><div class="roi-stat-val">${esc(fmtTokens(proi.total_input_tokens))}</div><div class="roi-stat-lbl">新增输入 Tokens</div></div>
            <div><div class="roi-stat-val">${esc(fmtTokens(proi.total_cache_read_tokens))} (${esc(proi.cache_hit_pct ?? 0)}%)</div><div class="roi-stat-lbl">缓存命中</div></div>
            <div><div class="roi-stat-val">${esc(fmtTokens(proi.total_output_tokens))}</div><div class="roi-stat-lbl">输出 Tokens</div></div>
            <div><div class="roi-stat-val">${esc(proi.total_turns ?? 0)} 轮 / ${esc(proi.total_tools ?? 0)} 次</div><div class="roi-stat-lbl">推理与工具调用</div></div>
          </div>
        </div>
        <div class="roi-panel">
          <div class="roi-panel-title">${esc(labelMap[roiWindow] || '周期')}业务产出与效能</div>
          <div class="roi-metrics">
            <div><div class="roi-stat-val">${esc(proi.session_count ?? 0)} 次 (${esc(proi.domain_session_count ?? 0)} 本域)</div><div class="roi-stat-lbl">任务会话数</div></div>
            <div><div class="roi-stat-val">${esc(proi.total_deliverables ?? 0)} 份</div><div class="roi-stat-lbl">累计业务交付物</div></div>
            <div><div class="roi-stat-val">${esc(proi.tool_success_rate_pct ?? 100)}%</div><div class="roi-stat-lbl">工具成功率</div></div>
            <div><div class="roi-stat-val">${esc(fmtTokens(proi.avg_tokens_per_session))} · ${esc(fmtMs(proi.avg_duration_ms))}</div><div class="roi-stat-lbl">单任务均值</div></div>
          </div>
        </div>`;
    }

    el('traceModelTable').innerHTML = models.length
      ? `<thead><tr><th>模型</th><th>轮次</th><th>新增输入</th><th>缓存命中</th><th>输出</th><th>Token 占比</th></tr></thead><tbody>${models
          .map(
            (m) => `<tr>
              <td><strong>${esc(m.model)}</strong></td>
              <td>${esc(m.turns)}</td>
              <td>${esc(fmtTokens(m.input_tokens))}</td>
              <td>${esc(fmtTokens(m.cache_read_tokens))} (${esc(m.cache_hit_pct)}%)</td>
              <td>${esc(fmtTokens(m.output_tokens))}</td>
              <td><span class="roi-share-track"><span class="roi-share-fill" style="width:${Math.min(100, Number(m.share_pct || 0))}%;"></span></span>${esc(m.share_pct)}%</td>
            </tr>`
          )
          .join('')}</tbody>`
      : '<tbody><tr><td class="muted">暂无模型 Token 统计数据。</td></tr></tbody>';
  }

  function renderAgentTrace(trace: any): void {
    currentTrace = trace;
    const sum = trace?.summary || {};
    if (Array.isArray(trace?.sessions)) {
      cachedSessions = trace.sessions;
    }
    if (trace?.period_roi) {
      cachedPeriodRoi = trace.period_roi;
    }
    const sessions: any[] = cachedSessions || [];

    const sel = el('traceSessionSelect') as HTMLSelectElement;
    const activeCid = String(trace?.conversation_id || '');
    const optsHtml = [
      '<option value="__auto__">自动跟随当前活跃会话</option>',
      ...sessions.map((s) => {
        const tag = s.is_active_live ? '[活跃]' : s.domain_match ? '[本域]' : s.is_dev_workspace ? '[研发]' : '[其他]';
        const timeStr = String(s.updated_at || '').slice(5, 16).replace('T', ' ');
        return `<option value="${esc(s.id)}">${esc(tag)} ${esc(s.title || s.id.slice(0, 8))} (${s.tool_count || 0}次 · ${esc(timeStr)})</option>`;
      }),
    ];
    sel.innerHTML = optsHtml.join('');
    if (traceFollowLive) {
      sel.value = '__auto__';
    } else if (activeCid && sessions.some((s) => s.id === activeCid)) {
      sel.value = activeCid;
      traceConversationId = activeCid;
    } else {
      sel.value = '__auto__';
    }

    const stMap: Record<string, string> = { running: '执行中', waiting_human: '待人工确认', error: '有异常', done: '已完成', idle: '空闲' };
    const pill = el('traceStatusPill');
    pill.setAttribute('data-state', trace?.status === 'done' ? 'executed' : (trace?.status || 'pending'));
    el('traceStatusText').textContent = stMap[trace?.status] || trace?.status || '待加载';

    const syncTime = String(trace?.synced_at || '').slice(11, 19);
    const followTag = traceFollowLive ? '自动跟随中' : '已锁定会话';
    const fallbackNote = trace?.fallback_all ? ' · 回退显示最近会话' : '';
    el('traceSourceHint').textContent = `${followTag} · ${activeCid ? `${activeCid.slice(0, 12)} (${trace?.title || ''})` : '—'} · 数据源: ${trace?.source || 'empty'}${sum.model ? ` · ${sum.model}` : ''}${fallbackNote}`;

    const banner = el('traceLiveBanner');
    const allSpansFlat = (trace?.turns || []).flatMap((t: any) => t.spans || []);
    const runningSpans = allSpansFlat.filter((s: any) => s.status === 'running');
    if (trace?.status === 'running') {
      banner.classList.add('is-live');
      const curRun = runningSpans[runningSpans.length - 1];
      el('traceSyncClock').textContent = curRun
        ? `正在执行: ${curRun.title || curRun.tool} (${fmtMs(curRun.duration_ms)}) · 同步 ${syncTime}`
        : `执行中 · 同步 ${syncTime}`;
    } else {
      banner.classList.remove('is-live');
      el('traceSyncClock').textContent = syncTime ? `已同步 ${syncTime}` : '';
    }

    renderAgentRoi(trace);

    const skills: string[] = sum.skills_loaded || [];
    const rules: string[] = sum.rules_loaded || [];
    const skillChips = [
      ...skills.map((sk) => `<span class="trace-badge cat-skill">Skill: ${esc(sk)}</span>`),
      ...rules.map((rl) => `<span class="trace-badge">Rule: ${esc(rl)}</span>`),
    ];
    el('traceSkillsBar').innerHTML = skillChips.length
      ? skillChips.join('')
      : '<span class="muted">本会话未显式通过 read_file 读取 SKILL.md / Rule。</span>';

    // Dynamic Call Flow (collapsed by default inside <details id="traceFlowDetails">)
    const flowGroups: any[] = trace?.flow_groups || [];
    el('traceFlowSummary').textContent = `${flowGroups.length} 个真实执行节点（点击展开）`;
    el('traceFlowCanvas').innerHTML = flowGroups.length
      ? flowGroups
          .map((g, idx) => {
            const arrow = idx < flowGroups.length - 1 ? '<div class="biz-arrow">→</div>' : '';
            const firstSid = (g.span_ids || [])[0] || '';
            const selCls = firstSid && firstSid === selectedSpanId ? 'selected' : '';
            return `<button type="button" class="trace-flow-node kind-${esc(g.kind)} st-${esc(g.status)} ${selCls}" data-sid="${esc(firstSid)}">
              <div style="display:flex;justify-content:space-between;gap:6px;align-items:center;">
                <strong style="font-size:11.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(g.title)}</strong>
                <span class="muted">${g.duration_ms ? esc(fmtMs(g.duration_ms)) : ''}</span>
              </div>
              <div class="muted" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(g.subtitle || '')}</div>
            </button>${arrow}`;
          })
          .join('')
      : '<div class="muted">暂无真实调用路径，等待 Agent 产生工具调用。</div>';

    // Waterfall Turns & Spans
    const turns: any[] = trace?.turns || [];
    const catLabel: Record<string, string> = {
      skill: 'SKILL',
      subagent: 'SUBAGENT',
      sql_mcp: 'SQL/MCP',
      command: 'CMD',
      file: 'FILE',
      hitl: 'HITL',
      meta: 'META',
      other: 'TOOL',
    };
    let foundSelected: { span: any; turn: any } | null = null;
    const turnHtml: string[] = [];

    turns.forEach((t) => {
      const allSpans: any[] = t.spans || [];
      const filtered = allSpans.filter((sp) => {
        if (traceCatFilter === 'all') return true;
        if (traceCatFilter === 'error') return sp.status === 'error';
        return sp.category === traceCatFilter;
      });
      if (!filtered.length) return;

      const rowsHtml = filtered
        .map((sp) => {
          if (sp.id === selectedSpanId) foundSelected = { span: sp, turn: t };
          const selCls = sp.id === selectedSpanId ? 'selected' : '';
          const children: any[] = sp.children || [];
          const isExp = expandedSubagents.has(sp.id);
          const subBtn = children.length
            ? `<button type="button" class="btn sm" data-toggle-sub="${esc(sp.id)}" style="padding:1px 6px;font-size:10px;">${isExp ? '▾ 收起' : `▸ ${children.length} 步`}</button>`
            : '';
          const off = Number(sp.offset_pct ?? 0);
          const wid = Number(sp.width_pct ?? 4);
          const mainRow = `<div class="trace-span-row ${selCls}" data-span-id="${esc(sp.id)}">
            <div class="trace-span-main">
              <span class="trace-badge cat-${esc(sp.category)}">${esc(catLabel[sp.category] || 'TOOL')}</span>
              <span class="trace-span-title" title="${esc(sp.title)}">${esc(sp.title)}</span>
              ${subBtn}
            </div>
            <div class="trace-dur">${sp.status === 'error' ? '❌ ' : sp.status === 'running' ? '⏳ ' : ''}${esc(fmtMs(sp.duration_ms))}</div>
            <div class="wf-bar-track" title="偏移 ${esc(fmtMs(sp.offset_ms))} · 耗时 ${esc(fmtMs(sp.duration_ms))}">
              <div class="wf-bar-fill st-${esc(sp.status)} cat-${esc(sp.category)}" style="left:${off}%;width:${wid}%;"></div>
            </div>
          </div>`;

          const childRows =
            isExp && children.length
              ? children
                  .map((ch) => {
                    if (ch.id === selectedSpanId) foundSelected = { span: ch, turn: t };
                    const cSel = ch.id === selectedSpanId ? 'selected' : '';
                    return `<div class="trace-span-row child-row ${cSel}" data-span-id="${esc(ch.id)}">
                      <div class="trace-span-main">
                        <span class="trace-badge cat-${esc(ch.category)}">↳ ${esc(catLabel[ch.category] || 'TOOL')}</span>
                        <span class="trace-span-title" title="${esc(ch.title)}">${esc(ch.title)}</span>
                      </div>
                      <div class="trace-dur">${esc(fmtMs(ch.duration_ms))}</div>
                      <div class="wf-bar-track"><div class="wf-bar-fill st-${esc(ch.status)}" style="left:0%;width:100%;opacity:.55;"></div></div>
                    </div>`;
                  })
                  .join('')
              : '';

          return mainRow + childRows;
        })
        .join('');

      turnHtml.push(`<div class="trace-turn-box">
        <div class="trace-turn-head">
          <strong>Turn ${esc(t.turn_no)} ${t.model ? `<span class="muted">(${esc(t.model)})</span>` : ''}</strong>
          <span class="muted">In ${esc(fmtTokens(t.input_tokens))} · Cache ${esc(fmtTokens(t.cache_read_tokens))} · Out ${esc(fmtTokens(t.output_tokens))}</span>
        </div>
        ${rowsHtml}
      </div>`);
    });

    el('traceWaterfall').innerHTML = turnHtml.length
      ? turnHtml.join('')
      : '<div class="muted">当前筛选条件下暂无工具调用记录。</div>';

    if (foundSelected) {
      renderTraceInspector((foundSelected as any).span, (foundSelected as any).turn);
    } else {
      renderTraceInspector(null, null);
    }

    el('traceFlowCanvas')
      .querySelectorAll<HTMLElement>('[data-sid]')
      .forEach((btn) => {
        btn.addEventListener('click', () => {
          const sid = btn.dataset.sid || '';
          if (!sid) return;
          selectedSpanId = sid;
          renderAgentTrace(currentTrace);
          const row = el('traceWaterfall').querySelector(`[data-span-id="${sid}"]`);
          row?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        });
      });

    el('traceWaterfall')
      .querySelectorAll<HTMLElement>('[data-toggle-sub]')
      .forEach((btn) => {
        btn.addEventListener('click', (e) => {
          e.stopPropagation();
          const sid = btn.dataset.toggleSub || '';
          if (!sid) return;
          if (expandedSubagents.has(sid)) expandedSubagents.delete(sid);
          else expandedSubagents.add(sid);
          renderAgentTrace(currentTrace);
        });
      });

    el('traceWaterfall')
      .querySelectorAll<HTMLElement>('[data-span-id]')
      .forEach((row) => {
        row.addEventListener('click', () => {
          selectedSpanId = row.dataset.spanId || '';
          renderAgentTrace(currentTrace);
        });
      });
  }

  async function load(forceFull = false): Promise<void> {
    if (traceBusy) return;
    traceBusy = true;
    try {
      const periodicRefresh = pollTickCount % 12 === 0;
      const includeSessions = forceFull || !cachedSessions || periodicRefresh;
      const includePeriodRoi = forceFull || !cachedPeriodRoi || periodicRefresh;
      pollTickCount += 1;
      const roiDaysNum = roiWindow === 'session' ? 7 : Number(roiWindow);
      const res = await app.callServerTool({
        name: toolName,
        arguments: {
          conversation_id: traceFollowLive ? '__auto__' : (traceConversationId || '__auto__'),
          domain_only: traceDomainOnly,
          follow_live: traceFollowLive,
          roi_days: roiDaysNum,
          include_period_roi: includePeriodRoi,
          include_sessions: includeSessions,
        },
      });
      const trace = (res?.structuredContent as any)?.trace;
      if (trace) renderAgentTrace(trace);
    } finally {
      traceBusy = false;
    }
  }

  function bindEvents(): void {
    el('btnRefreshTrace').addEventListener('click', () => void load(true));
    el('traceSessionSelect').addEventListener('change', () => {
      const val = (el('traceSessionSelect') as HTMLSelectElement).value || '__auto__';
      traceConversationId = val;
      traceFollowLive = val === '__auto__';
      selectedSpanId = '';
      void load(true);
    });
    el('chkTraceDomainOnly').addEventListener('change', () => {
      traceDomainOnly = (el('chkTraceDomainOnly') as HTMLInputElement).checked;
      traceConversationId = '__auto__';
      traceFollowLive = true;
      selectedSpanId = '';
      void load(true);
    });
    document.querySelectorAll<HTMLButtonElement>('#roiWindowSwitch .seg-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        roiWindow = (btn.dataset.roiw as any) || 'session';
        document.querySelectorAll<HTMLButtonElement>('#roiWindowSwitch .seg-btn').forEach((b) =>
          b.classList.toggle('active', b === btn)
        );
        if (roiWindow === 'session' && currentTrace) {
          renderAgentRoi(currentTrace);
        } else {
          void load(true);
        }
      });
    });
    document.querySelectorAll<HTMLButtonElement>('#traceCategoryFilters .chip-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        traceCatFilter = btn.dataset.tcat || 'all';
        document.querySelectorAll<HTMLButtonElement>('#traceCategoryFilters .chip-btn').forEach((b) =>
          b.classList.toggle('selected', b === btn)
        );
        if (currentTrace) renderAgentTrace(currentTrace);
      });
    });
  }

  function rerender(): void {
    if (currentTrace) renderAgentTrace(currentTrace);
  }

  return { bindEvents, load, rerender };
}
