import { useCallback, useEffect, useMemo, useState } from 'react'

const tabs = ['队册廊', '水位牌', '入队席', '出队席', '波迹屏', '综合哨', '段检台', '演阵表', '导出柜', '机况条']

async function api(path, opts) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
  })
  if (!res.ok) {
    const t = await res.text()
    throw new Error(t || res.statusText)
  }
  return res.json()
}

function Badge({ ok, text }) {
  return <span className={`badge ${ok ? 'ok' : 'bad'}`}>{text}</span>
}

function LevelGauge({ level, depth = 32 }) {
  const pct = Math.max(0, Math.min(100, ((Number(level) || 0) / depth) * 100))
  return (
    <div className="gauge-wrap">
      <div className="label">水位柱</div>
      <div className="gauge" aria-hidden="true">
        <div className="gauge-fill" style={{ height: `${pct}%` }} />
      </div>
      <div className="gauge-meta">{level ?? '-'} / {depth}</div>
    </div>
  )
}

function SeatTable({ rows, title, note }) {
  return (
    <div className="wave-board">
      <table>
        <thead>
          <tr>
            <th>节拍</th>
            <th>段</th>
            <th>深度档</th>
            <th>写数据</th>
            <th>读数据</th>
            <th>水位</th>
            <th>满</th>
            <th>空</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={`seat-${title}-${r.节拍}-${r.段}`}>
              <td>{r.节拍}</td>
              <td>{r.段}</td>
              <td>{r.深度档}</td>
              <td>{r.写数据}</td>
              <td>{r.读数据}</td>
              <td>{r.水位}</td>
              <td>{r.满}</td>
              <td>{r.空}</td>
            </tr>
          ))}
          {!rows.length && <tr><td colSpan={8}>尚无可对拍节拍，先跑仿真。</td></tr>}
        </tbody>
      </table>
      {note && <p className="note" style={{ padding: '0.5rem' }}>{note}</p>}
    </div>
  )
}

// 同轮对拍：席位节拍必须逐拍出现在波迹里，读数据与水位完全一致。
function reconcile(seatRows, waveRows) {
  if (!seatRows?.length) return { ok: false, miss: '席位无节拍' }
  const wave = new Map((waveRows || []).map((r) => [`${r.节拍}|${r.段}`, r]))
  const bad = []
  for (const r of seatRows) {
    const w = wave.get(`${r.节拍}|${r.段}`)
    if (!w || w.读数据 !== r.读数据 || w.水位 !== r.水位) {
      bad.push(r.节拍)
    }
  }
  return {
    ok: bad.length === 0,
    miss: bad.length ? `打架节拍：${bad.slice(0, 6).join(',')}` : '逐拍一致',
  }
}

export default function App() {
  const [tab, setTab] = useState('队册廊')
  const [busy, setBusy] = useState(false)
  const [flash, setFlash] = useState('')
  const [status, setStatus] = useState(null)
  const [catalog, setCatalog] = useState(null)
  const [level, setLevel] = useState(null)
  const [wave, setWave] = useState(null)
  const [seatIn, setSeatIn] = useState(null)
  const [seatOut, setSeatOut] = useState(null)
  const [limits, setLimits] = useState(null)
  const [synth, setSynth] = useState(null)
  const [drills, setDrills] = useState([])
  const [drillRows, setDrillRows] = useState([])
  const [segments, setSegments] = useState([])
  const [segRows, setSegRows] = useState([])
  const [exportText, setExportText] = useState('')
  const [exports, setExports] = useState([])

  const depthHint = useMemo(() => {
    const last = (wave?.节拍 || []).slice(-1)[0]
    if (!last) return 32
    if (last.深度档 === 0) return 8
    if (last.深度档 === 1) return 16
    return 32
  }, [wave])

  const inCheck = useMemo(
    () => reconcile(seatIn?.节拍 || [], wave?.节拍 || []),
    [seatIn, wave],
  )
  const outCheck = useMemo(
    () => reconcile(seatOut?.节拍 || [], wave?.节拍 || []),
    [seatOut, wave],
  )

  const refreshStatus = useCallback(async () => {
    setStatus(await api('/api/status'))
  }, [])

  const loadSeats = useCallback(async () => {
    const [l, w, si, so] = await Promise.all([
      api('/api/level'),
      api('/api/wave'),
      api('/api/seat/in'),
      api('/api/seat/out'),
    ])
    setLevel(l)
    setWave(w)
    setSeatIn(si)
    setSeatOut(so)
  }, [])

  const loadExports = useCallback(async () => {
    const r = await api('/api/exports')
    setExports(r.导出 || [])
  }, [])

  const loadTab = useCallback(
    async (name) => {
      setBusy(true)
      setFlash('')
      try {
        if (name === '机况条' || name === '队册廊') await refreshStatus()
        if (name === '队册廊') setCatalog(await api('/api/catalog'))
        if (name === '水位牌') setLevel(await api('/api/level'))
        if (name === '入队席' || name === '出队席' || name === '波迹屏') await loadSeats()
        if (name === '综合哨') {
          const r = await api('/api/limits')
          setLimits(r.门槛)
        }
        if (name === '段检台') {
          const r = await api('/api/segments')
          setSegments(r.段 || [])
        }
        if (name === '演阵表') {
          const d = await api('/api/drills')
          setDrills(d.演阵 || [])
        }
        if (name === '导出柜') await loadExports()
      } catch (e) {
        setFlash(String(e.message || e))
      } finally {
        setBusy(false)
      }
    },
    [refreshStatus, loadSeats, loadExports],
  )

  useEffect(() => {
    loadTab(tab)
  }, [tab, loadTab])

  useEffect(() => {
    refreshStatus().catch(() => {})
  }, [refreshStatus])

  async function runSim() {
    setBusy(true)
    setFlash('')
    try {
      const r = await api('/api/sim/run', { method: 'POST', body: JSON.stringify({ 段: 0, 轮数: 4 }) })
      await loadSeats()
      setLimits(r.门槛)
      setFlash(
        r.仿真?.通过
          ? `仿真通过 · 段 ${r.仿真?.段} · ${r.仿真?.耗时毫秒} ms · 读数据失败 ${r.仿真?.数据失败}`
          : `仿真未过 · ${r.仿真?.日志摘要} · 读数据失败 ${r.仿真?.数据失败}`,
      )
      await refreshStatus()
    } catch (e) {
      setFlash(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  async function runSynth() {
    setBusy(true)
    setFlash('')
    try {
      const r = await api('/api/synth/run', { method: 'POST' })
      setSynth(r.综合)
      setLimits(r.门槛)
      setFlash(r.综合?.通过 ? `综合通过 · 锁存告警 ${r.综合?.锁存告警}` : r.综合?.说明)
      await refreshStatus()
    } catch (e) {
      setFlash(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  async function runSegments() {
    setBusy(true)
    setFlash('')
    try {
      const r = await api('/api/segment/run-all', { method: 'POST' })
      setSegRows(r.分段 || [])
      setLimits(r.门槛)
      const segList = r.分段 || []
      const first = segList[0]?.仿真?.节拍
      if (first) await loadSeats()
      setFlash(
        `三段检台 · ${r.三段通过 ? '全过' : '未过'} · 未过 ${r.未过条数} · 耗时 ${r.耗时毫秒} ms`,
      )
      await refreshStatus()
    } catch (e) {
      setFlash(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  async function runSingleSegment(seg) {
    setBusy(true)
    setFlash('')
    try {
      const r = await api('/api/segment/run', {
        method: 'POST',
        body: JSON.stringify({ 段: seg, 轮数: 4 }),
      })
      const row = r.结果
      setSegRows((prev) => [row, ...prev.filter((x) => x.段 !== seg)])
      setLimits(r.门槛)
      setFlash(
        `${row.段名} · ${row.核对通过 ? '过门' : '未过'} · 轮 ${row.实际轮数} · 锁存 ${row.综合?.锁存告警}`,
      )
      await loadSeats()
      await refreshStatus()
    } catch (e) {
      setFlash(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  async function runDrill(code) {
    setBusy(true)
    setFlash('')
    try {
      const r = await api('/api/drill/run', {
        method: 'POST',
        body: JSON.stringify({ 编号: code }),
      })
      setDrillRows((prev) => [r.结果, ...prev].slice(0, 20))
      setLimits(r.门槛)
      setFlash(`${r.结果.标题} · ${r.结果.核对通过 ? '核对通过' : '未过'}`)
      await refreshStatus()
    } catch (e) {
      setFlash(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  async function runAllDrills() {
    setBusy(true)
    setFlash('')
    try {
      const r = await api('/api/drill/run-all', { method: 'POST' })
      setDrillRows(r.明细 || [])
      setLimits(r.门槛)
      setFlash(`整批演阵 · 未过 ${r.未过条数} · 耗时 ${r.耗时毫秒} ms`)
      await refreshStatus()
    } catch (e) {
      setFlash(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  async function exportSummary() {
    setBusy(true)
    try {
      const r = await api('/api/export/summary', { method: 'POST' })
      setExportText(r.正文 || '')
      setFlash(r.整包通过 ? '摘要已导出 · 门闩全过' : '摘要已导出 · 仍有门未过')
      await loadExports()
    } catch (e) {
      setFlash(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  async function exportKind(kind) {
    setBusy(true)
    setFlash('')
    try {
      const r = await api(`/api/export/${kind}`, { method: 'POST' })
      setExportText(r.正文 || '')
      setFlash(`${kind} 导出 · ${r.时间戳}`)
      await loadExports()
      await refreshStatus()
    } catch (e) {
      setFlash(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  const headCopy = {
    队册廊: '三套环深入册。点开水位牌看柱位，再到波迹屏对节拍。',
    水位牌: '满、空、当前水位与最近读数据。左侧水位柱按最近仿真末态抬升。',
    入队席: '写使能拍的写数据与水位；与波迹屏同轮逐拍对拍，读数据不得各说各话。',
    出队席: '读使能拍的读数据与水位；与波迹屏同轮逐拍对拍，缺席整笔未完成。',
    波迹屏: '仿真节拍时间线。深色板只出表格字段，读数据与水位为唯一真相。',
    综合哨: '综合锁存检查与耗时门闩。任一门红整次未完成。',
    段检台: '空态同拍 / 半满同拍 / 满态同拍三段，各至少四轮，段末立刻综合且锁存须零。',
    演阵表: '内置满空、水位与同拍演阵。跑完再回综合哨核对。',
    导出柜: '红态、绿态、负例导出。红绿时间戳可分，段间摘要可核水位与读数据痕迹。',
    机况条: '服务计数与工具链就绪。仿真/综合次数全程递增。',
  }

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand-mark">
          <h1>环队</h1>
          <span>同步环形队列观测台</span>
        </div>
        <div className="live-chips">
          <span className={`chip ${status?.仿真器就绪 ? 'on' : 'off'}`}>
            仿真器 {status?.仿真器就绪 ? '就绪' : '未就绪'}
          </span>
          <span className={`chip ${status?.综合器就绪 ? 'on' : 'off'}`}>
            综合器 {status?.综合器就绪 ? '就绪' : '未就绪'}
          </span>
          <span className="chip">仿真 {status?.仿真次数 ?? 0}</span>
          <span className="chip">综合 {status?.综合次数 ?? 0}</span>
          <span className="chip">导出 {status?.导出次数 ?? 0}</span>
        </div>
      </header>

      <div className="workspace">
        <nav className="rail" aria-label="观测面">
          {tabs.map((name) => (
            <button
              key={name}
              type="button"
              className={tab === name ? 'on' : ''}
              onClick={() => setTab(name)}
            >
              {name}
            </button>
          ))}
        </nav>

        <main className="stage">
          <div className="stage-head">
            <div>
              <h2>{tab}</h2>
              <p>{headCopy[tab]}</p>
            </div>
            <div className="ops">
              {(tab === '水位牌' || tab === '入队席' || tab === '出队席' || tab === '波迹屏' || tab === '综合哨') && (
                <button className="btn" disabled={busy} onClick={runSim}>跑仿真</button>
              )}
              {tab === '综合哨' && (
                <button className="btn ghost" disabled={busy} onClick={runSynth}>跑综合</button>
              )}
              {tab === '段检台' && (
                <button className="btn" disabled={busy} onClick={runSegments}>跑三段</button>
              )}
              {(tab === '波迹屏' || tab === '综合哨' || tab === '导出柜') && (
                <button className="btn ghost" disabled={busy} onClick={exportSummary}>导出队况摘要</button>
              )}
              {tab === '导出柜' && (
                <>
                  <button className="btn ghost" disabled={busy} onClick={() => exportKind('red')}>红态导出</button>
                  <button className="btn ghost" disabled={busy} onClick={() => exportKind('green')}>绿态导出</button>
                  <button className="btn ghost" disabled={busy} onClick={() => exportKind('negative')}>负例导出</button>
                </>
              )}
              {tab === '演阵表' && (
                <button className="btn" disabled={busy} onClick={runAllDrills}>跑全部演阵</button>
              )}
              <button className="btn ghost" disabled={busy} onClick={() => loadTab(tab)}>刷新本面</button>
            </div>
          </div>

          {tab === '队册廊' && (
            <div className="slot-grid">
              {(catalog?.实例 || []).map((p) => (
                <article className="slot" key={p.编号}>
                  <span className="code">{p.编号}</span>
                  <strong>{p.队名}</strong>
                  <dl>
                    <dt>深度</dt><dd>{p.深度}</dd>
                    <dt>位宽</dt><dd>{p.位宽}</dd>
                    <dt>几乎满线</dt><dd>{p.几乎满线}</dd>
                    <dt>几乎空线</dt><dd>{p.几乎空线}</dd>
                  </dl>
                  <p className="note">{p.说明}</p>
                </article>
              ))}
              <div className="slot-grid" style={{ gridColumn: '1 / -1' }}>
                {(catalog?.段 || []).map((s) => (
                  <article className="slot" key={s.编号}>
                    <span className="code">段 {s.编号}</span>
                    <strong>{s.段名}</strong>
                    <dl>
                      <dt>轮数</dt><dd>{s.轮数}</dd>
                      <dt>主档</dt><dd>R08</dd>
                    </dl>
                    <p className="note">{s.说明}</p>
                  </article>
                ))}
              </div>
            </div>
          )}

          {tab === '水位牌' && (
            <div className="layout-split">
              <LevelGauge level={level?.水位} depth={depthHint} />
              <div>
                <div className="meter-row">
                  <div className="meter"><span className="k">水位</span><span className="v">{level?.水位 ?? '-'}</span></div>
                  <div className="meter"><span className="k">满 / 空</span><span className="v">{level?.满 ?? '-'} / {level?.空 ?? '-'}</span></div>
                  <div className="meter"><span className="k">末读数据</span><span className="v">{level?.读数据 ?? '-'}</span></div>
                  <div className="meter"><span className="k">仿真</span>
                    <span className={`v ${level?.仿真通过 ? 'ok' : 'bad'}`}>
                      {level?.仿真通过 ? '通过' : '未过/未知'}
                    </span>
                  </div>
                </div>
                <p className="note">{level?.说明}</p>
              </div>
            </div>
          )}

          {(tab === '入队席' || tab === '出队席') && (
            <div className="layout-split">
              <LevelGauge level={level?.水位} depth={depthHint} />
              <div>
                <div className="meter-row">
                  <div className="meter"><span className="k">水位</span><span className="v">{level?.水位 ?? '-'}</span></div>
                  <div className="meter"><span className="k">末读数据</span><span className="v">{level?.读数据 ?? '-'}</span></div>
                  <div className="meter"><span className="k">{tab}对拍</span>
                    <span className={`v ${(tab === '入队席' ? inCheck : outCheck).ok ? 'ok' : 'bad'}`}>
                      {(tab === '入队席' ? inCheck : outCheck).ok ? '一致' : '打架'}
                    </span>
                  </div>
                </div>
                <p className="note">
                  {tab === '入队席' && '写使能拍的读数据与水位逐拍对齐波迹屏；不一致即整笔未完成。'}
                  {tab === '出队席' && '读使能拍的读数据与水位逐拍对齐波迹屏；两边结论打架时一过一红。'}
                </p>
                <SeatTable
                  rows={tab === '入队席' ? seatIn?.节拍 || [] : seatOut?.节拍 || []}
                  title={tab}
                  note={`${(tab === '入队席' ? inCheck : outCheck).miss} · 席位 ${
                    (tab === '入队席' ? seatIn : seatOut)?.席位 || tab
                  } · 段 ${(tab === '入队席' ? seatIn : seatOut)?.段 ?? '-'}`}
                />
              </div>
            </div>
          )}

          {tab === '波迹屏' && (
            <>
              <div className="meter-row">
                <div className="meter"><span className="k">段</span><span className="v">{wave?.段 ?? '-'}</span></div>
                <div className="meter"><span className="k">末态水位</span><span className="v">{level?.水位 ?? '-'}</span></div>
                <div className="meter"><span className="k">末读数据</span><span className="v">{level?.读数据 ?? '-'}</span></div>
                <div className="meter"><span className="k">入队席</span>
                  <span className={`v ${inCheck.ok ? 'ok' : 'bad'}`}>{inCheck.ok ? '一致' : '打架'}</span>
                </div>
                <div className="meter"><span className="k">出队席</span>
                  <span className={`v ${outCheck.ok ? 'ok' : 'bad'}`}>{outCheck.ok ? '一致' : '打架'}</span>
                </div>
              </div>
              <p className="note">{wave?.摘要}</p>
              <div className="wave-board">
                <table>
                  <thead>
                    <tr>
                      <th>节拍</th>
                      <th>段</th>
                      <th>深度档</th>
                      <th>写</th>
                      <th>写数据</th>
                      <th>读</th>
                      <th>读数据</th>
                      <th>满</th>
                      <th>空</th>
                      <th>水位</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(wave?.节拍 || []).slice(-80).map((r) => (
                      <tr key={`${r.节拍}-${r.段}-${r.深度档}`}>
                        <td>{r.节拍}</td>
                        <td>{r.段}</td>
                        <td>{r.深度档}</td>
                        <td>{r.写使能}</td>
                        <td>{r.写数据}</td>
                        <td>{r.读使能}</td>
                        <td>{r.读数据}</td>
                        <td>{r.满}</td>
                        <td>{r.空}</td>
                        <td>{r.水位}</td>
                      </tr>
                    ))}
                    {!(wave?.节拍 || []).length && (
                      <tr><td colSpan={10}>尚未跑仿真，或节拍为空。</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
              {exportText && <div className="export-box">{exportText}</div>}
            </>
          )}

          {tab === '综合哨' && (
            <>
              {synth && (
                <div className="meter-row">
                  <div className="meter">
                    <span className="k">锁存告警</span>
                    <span className={`v ${synth.锁存告警 ? 'bad' : 'ok'}`}>{synth.锁存告警}</span>
                  </div>
                  <div className="meter">
                    <span className="k">综合耗时</span>
                    <span className="v">{synth.耗时毫秒} ms</span>
                  </div>
                </div>
              )}
              <table className="plain-table">
                <thead><tr><th>门闩</th><th>结果</th><th>说明</th></tr></thead>
                <tbody>
                  {limits && Object.entries(limits).map(([k, g]) => (
                    <tr key={k}>
                      <td>{k}</td>
                      <td><Badge ok={!!g.通过} text={g.通过 ? '通过' : '未过'} /></td>
                      <td>{g.说明}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {exportText && <div className="export-box">{exportText}</div>}
            </>
          )}

          {tab === '段检台' && (
            <>
              <div className="slot-grid">
                {segments.map((s) => (
                  <article className="slot" key={s.编号}>
                    <span className="code">段 {s.编号}</span>
                    <strong>{s.段名}</strong>
                    <p className="note">{s.说明}</p>
                    <div style={{ display: 'flex', gap: '0.4rem', alignItems: 'center' }}>
                      <button className="btn ghost" disabled={busy} onClick={() => runSingleSegment(s.编号)}>
                        跑本段
                      </button>
                      <Badge ok={s.已跑 && s.过门} text={s.已跑 ? (s.过门 ? '过门' : '未过') : '未跑'} />
                    </div>
                  </article>
                ))}
              </div>
              <table className="plain-table" style={{ marginTop: '1rem' }}>
                <thead>
                  <tr>
                    <th>段</th><th>轮数</th><th>仿真</th><th>读数据/水位失败</th>
                    <th>锁存</th><th>四席对拍</th><th>结论</th>
                  </tr>
                </thead>
                <tbody>
                  {segRows.map((r) => (
                    <tr key={`seg-${r.段}`}>
                      <td>{r.段} · {r.段名}</td>
                      <td>{r.实际轮数} / 需 {r.要求轮数}</td>
                      <td><Badge ok={!!r.仿真?.通过} text={r.仿真?.通过 ? '过' : '未过'} /></td>
                      <td>{r.仿真?.数据失败} / {r.仿真?.水位失败}</td>
                      <td><Badge ok={!r.综合?.锁存告警} text={`${r.综合?.锁存告警 ?? '-'}`} /></td>
                      <td><Badge ok={!!r.对拍?.一致} text={r.对拍?.一致 ? '一致' : '缺席'} /></td>
                      <td><Badge ok={!!r.核对通过} text={r.核对通过 ? '过门' : '未过'} /></td>
                    </tr>
                  ))}
                  {!segRows.length && <tr><td colSpan={7}>尚未跑段检。</td></tr>}
                </tbody>
              </table>
              <p className="note">分段表格：段末立刻综合，轮数不足四轮或锁存非零即整段未过。</p>
            </>
          )}

          {tab === '演阵表' && (
            <div className="twin">
              <table className="plain-table">
                <thead><tr><th>编号</th><th>标题</th><th>期望</th><th /></tr></thead>
                <tbody>
                  {drills.map((d) => (
                    <tr key={d.编号}>
                      <td>{d.编号}</td>
                      <td>
                        <div>{d.标题}</div>
                        <div className="note">{d.说明}</div>
                      </td>
                      <td>{d.期望}</td>
                      <td>
                        <button className="btn ghost" disabled={busy} onClick={() => runDrill(d.编号)}>跑演阵</button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <div>
                <h2 style={{ margin: '0 0 0.55rem', fontSize: '1.1rem' }}>最近结果</h2>
                {!drillRows.length && <p className="note">尚未跑演阵。</p>}
                <table className="plain-table">
                  <thead><tr><th>编号</th><th>结果</th><th>说明</th></tr></thead>
                  <tbody>
                    {drillRows.map((r, i) => (
                      <tr key={`${r.编号}-${i}`}>
                        <td>{r.编号}</td>
                        <td><Badge ok={!!r.核对通过} text={r.核对通过 ? '通过' : '未过'} /></td>
                        <td>{r.说明}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {tab === '导出柜' && (
            <>
              <table className="plain-table">
                <thead><tr><th>时间戳</th><th>类别</th><th>文件</th><th>大小</th></tr></thead>
                <tbody>
                  {exports.map((e) => (
                    <tr key={e.文件}>
                      <td>{e.时间戳}</td>
                      <td>{e.类别}</td>
                      <td>{e.文件}</td>
                      <td>{e.大小} B</td>
                    </tr>
                  ))}
                  {!exports.length && <tr><td colSpan={4}>尚未导出。先点红态 / 绿态 / 负例导出。</td></tr>}
                </tbody>
              </table>
              {exportText && <div className="export-box">{exportText}</div>}
            </>
          )}

          {tab === '机况条' && status && (
            <div className="meter-row">
              <div className="meter"><span className="k">仿真次数</span><span className="v">{status.仿真次数}</span></div>
              <div className="meter"><span className="k">综合次数</span><span className="v">{status.综合次数}</span></div>
              <div className="meter"><span className="k">演阵次数</span><span className="v">{status.演阵次数}</span></div>
              <div className="meter"><span className="k">进程异常</span>
                <span className={`v ${status.进程异常 ? 'bad' : 'ok'}`}>{status.进程异常}</span>
              </div>
              <div className="meter"><span className="k">导出次数</span><span className="v">{status.导出次数}</span></div>
              <div className="meter"><span className="k">次数递增</span>
                <span className={`v ${status.机况递增 ? 'ok' : 'bad'}`}>{status.机况递增 ? '是' : '否'}</span>
              </div>
            </div>
          )}

          {flash && <p className="flash">{flash}</p>}
        </main>
      </div>
    </div>
  )
}
