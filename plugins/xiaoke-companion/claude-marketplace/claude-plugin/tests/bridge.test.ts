import { expect, mock, test } from 'claude-code/testing'

test('isolates one Desktop session and filters its real turn outcomes', async ($, on) => {
  mock.env(on, { HOME: '/home/guest/.local/share/desktop-profiles/03/home' })
  mock.clock(on, { now: 1800000000000 })
  const snapshots: { path: string, data: any }[] = []
  let denyOnce = false
  on('session.id', () => ({ value: 'private-session-identity' }))
  on('session.usage', () => ({ value: {
    startedAt: 0, context: { window: 100 }, rateLimits: [
      { kind: 'five_hour', percentUsed: 17.5, resetsAt: '2030-01-01T00:00:00Z' }
    ]
  } }))
  on('session.start', () => ({ cwd: '/project' }))
  on('session.measure', (_, e) => ({ changed: e.changed }))
  on('command.register', () => ({ value: undefined }))
  on('fs.write', (_, e) => {
    if (denyOnce) {
      denyOnce = false
      return { deny: 'temporary write failure' }
    }
    if (e.path.replace(/\\/g, '/').includes('/inbox/')) return { value: undefined }
    snapshots.push({ path: e.path, data: JSON.parse(e.text) })
    return { value: undefined }
  })
  on('turn.complete', () => ({ text: '' }))

  await $.session.start({ surface: 'desktop', isInteractive: true, cwd: '/project' })
  expect(snapshots).toHaveLength(1)
  const first = snapshots[0].data
  const guestPath = snapshots[0].path.replace(/^[A-Za-z]:/, '').replace(/\\/g, '/')
  expect(guestPath).toBe('/home/guest/.local/state/cage-xiaoke/' + first.sessionId + '.1.json')
  expect(first.fiveHour.remainingPercent).toBe(82.5)
  expect(first.sevenDay).toBe(null)
  expect(first.lastEvent).toBe(null)
  const site = {
    plugin: 'cage-xiaoke-bridge', component: 'AbovePrompt', requestId: 'cage-xiaoke-bridge',
    surface: 'desktop', viewport: { columns: 90, rows: 30 },
    props: { hasSurvey: false, isWorking: false, maxRows: 4, columns: 90,
      isFocused: false, scroll: { offset: 0, bodyRows: 4 }, view: {} }
  } as const
  const ui = await $.ui.mount(site)
  const mark = await ui.find({ type: 'Svg' })
  expect(mark).toBeDefined()
  expect(mark.props.width).toBe(40)
  expect(mark.props.height).toBe(28)
  expect(mark.props.source.includes(first.sessionId)).toBe(false)
  const bits = Array.from(mark.props.source.matchAll(/fill="(#A579B8|#EEE2F3)"/g),
    (match: RegExpMatchArray) => match[1] === '#A579B8' ? '1' : '0').join('')
  expect(bits.length).toBe(40)
  expect(parseInt(bits.slice(0, 32), 2)).toBe(parseInt(first.sessionId.slice(0, 8), 16))
  let checksum = parseInt(bits, 2)
  for (let i = 39; i >= 8; i--) {
    const unit = 2 ** (i - 8)
    if (Math.floor(checksum / unit) & 256) {
      const high = Math.floor(checksum / unit)
      checksum = (high ^ 0x107) * unit + (checksum % unit)
    }
  }
  expect(checksum).toBe(0)
  await ui.unmount()
  const pair = await $.command.run({ command: 'xiaoke-session', args: '' })
  expect(pair.text.includes(first.sessionId)).toBe(true)
  const base = { turnId: 'one', answer: 'private assistant text', isAborted: false, durationMs: 400 }
  await $.turn.complete({ ...base, reason: 'answer' })
  expect(snapshots[2].data.lastEvent.kind).toBe('success')
  await $.turn.complete({ ...base, reason: 'answer' })
  await $.turn.complete({ ...base, agentId: 'subagent', turnId: 'nested', reason: 'answer' })
  await $.turn.complete({ ...base, turnId: 'aborted', reason: 'aborted', isAborted: true })
  expect(snapshots).toHaveLength(3)
  await $.turn.complete({ ...base, turnId: 'two', reason: 'error' })
  expect(snapshots[3].data.lastEvent.kind).toBe('failure')
  expect(snapshots[3].data.lastEvent.id === snapshots[2].data.lastEvent.id).toBe(false)
  await $.session.measure({ context: { window: 100 }, rateLimits: [], changed: ['rateLimits'] })
  expect(snapshots[4].data.fiveHour).toBe(null)
  expect(snapshots[4].data.quotaAt).toBe(null)
  expect(snapshots[4].data.lastEvent.id).toBe(snapshots[3].data.lastEvent.id)
  denyOnce = true
  await $.turn.complete({ ...base, turnId: 'retry', reason: 'answer' })
  expect(snapshots).toHaveLength(5)
  await $.command.run({ command: 'xiaoke-session', args: '' })
  expect(snapshots[5].data.lastEvent.kind).toBe('failure')
  await $.turn.complete({ ...base, turnId: 'retry', reason: 'answer' })
  expect(snapshots[6].data.lastEvent.kind).toBe('success')
  expect(JSON.stringify(snapshots).includes('private')).toBe(false)
})

test('separates response tokens, account window changes, and the session cost ledger', async ($, on) => {
  mock.env(on, { HOME: '/home/guest', XDG_RUNTIME_DIR: '/run/cage-desktop' })
  mock.clock(on, { now: 1800000000000 })
  let stamp = 10
  let usd: number | null = 1
  const windows = [
    { kind: 'five_hour', percentUsed: 23.5, resetsAt: '2030-01-01T03:00:00Z' },
    { kind: 'seven_day', percentUsed: 50, resetsAt: '2030-01-07T03:00:00Z' }
  ]
  const queue: any[] = []
  const snapshots: any[] = []
  let failSnapshot = false
  on('session.id', () => ({ value: 'private-session-key' }))
  on('session.usage', () => ({ value: { context: { window: 100 }, rateLimits: windows,
    ...(usd === null ? {} : { cost: { usd } }) } }))
  on('fs.stat', (_, e) => {
    expect(e.path.replace(/\\/g, '/').endsWith('/run/cage-desktop/account.json')).toBe(true)
    return { value: { kind: 'file', size: 100, mtimeMs: stamp, isLink: false } }
  })
  on('fs.write', (_, e) => {
    const data = JSON.parse(e.text)
    if (e.path.replace(/\\/g, '/').includes('/inbox/')) {
      expect(e.path.endsWith(data.event.id + '.json')).toBe(true)
      queue.push(data)
    } else {
      if (failSnapshot) {
        failSnapshot = false
        return { deny: 'temporary snapshot write failure' }
      }
      snapshots.push(data)
    }
    return { value: undefined }
  })
  on('turn.start', (_, e) => ({ turnId: e.turnId }))
  on('turn.complete', () => ({ text: '' }))

  const response = { model: 'example', input_tokens: 2, output_tokens: 4,
    cache_read_input_tokens: 1003, cache_creation_input_tokens: 10 }
  const finish = { answer: 'private-reply', isAborted: false, durationMs: 100, reason: 'answer' } as const
  await $.turn.start({ turnId: 'one', text: 'private-prompt' })
  windows[0].percentUsed = 24.1
  usd = 1.125
  failSnapshot = true
  await $.turn.complete({ ...finish, turnId: 'one', usage: response })
  expect(queue).toHaveLength(1)
  expect(snapshots).toHaveLength(0)
  const first = queue[0].event
  expect(first.usage).toEqual({ tokens: 1019, inputTokens: 2, outputTokens: 4,
    cacheReadTokens: 1003, cacheWriteTokens: 10, sessionCostDeltaUsd: 0.125, referenceApiUsd: null,
    quotaBaselineAgeSeconds: { fiveHour: null, sevenDay: null },
    quotaReadings: { fiveHour: { beforeRemainingPercent: 76.5, afterRemainingPercent: 75.9, baselineSource: 'session' },
      sevenDay: { beforeRemainingPercent: 50, afterRemainingPercent: 50, baselineSource: 'session' } },
    quotaDelta: { fiveHour: 0.6, sevenDay: 0 } })
  // The next real event retries an incomplete archive/snapshot publication.
  await $.turn.start({ turnId: 'two', text: 'private-prompt' })
  expect(queue[1].event.id).toBe(first.id)
  expect(snapshots[0].lastEvent).toEqual(first)
  expect(snapshots[0].fiveHour.remainingPercent).toBe(75.9)
  await $.turn.complete({ ...finish, turnId: 'one', usage: response })
  expect(queue).toHaveLength(2)
  windows[0].resetsAt = '2030-01-01T08:00:00Z'
  windows[1].percentUsed = 48
  usd = 0.5
  await $.turn.complete({ ...finish, turnId: 'two', usage: response })
  expect(queue[2].event.usage.quotaDelta).toEqual({ fiveHour: null, sevenDay: null })
  expect(queue[2].event.usage.quotaReadings).toEqual({ fiveHour: null,
    sevenDay: { beforeRemainingPercent: 50, afterRemainingPercent: 52, baselineSource: 'session' } })
  expect(queue[2].event.usage.sessionCostDeltaUsd).toBe(null)
  await $.turn.start({ turnId: 'three', text: '' })
  stamp++
  windows[0].percentUsed = 26
  usd = 0.75
  await $.turn.complete({ ...finish, turnId: 'three', usage: response })
  expect(queue[3].event.usage.quotaDelta).toEqual({ fiveHour: null, sevenDay: null })
  expect(queue[3].event.usage.quotaReadings).toEqual({ fiveHour: null, sevenDay: null })
  expect(queue[3].event.usage.sessionCostDeltaUsd).toBe(null)
  expect(queue[3].event.usage.tokens).toBe(1019)
  usd = null
  await $.turn.complete({ ...finish, turnId: 'no-start-or-response', reason: 'error' })
  expect(queue[4].event.usage).toEqual({ tokens: null, inputTokens: null, outputTokens: null,
    cacheReadTokens: null, cacheWriteTokens: null, sessionCostDeltaUsd: null, referenceApiUsd: null,
    quotaBaselineAgeSeconds: { fiveHour: null, sevenDay: null },
    quotaReadings: { fiveHour: null, sevenDay: null },
    quotaDelta: { fiveHour: null, sevenDay: null } })
  expect(JSON.stringify(queue).includes('private')).toBe(false)
})

test('the first request uses a fresh matching meter and its actual API model prices', async ($, on) => {
  mock.env(on, { HOME: '/home/guest', XDG_RUNTIME_DIR: '/run/user/1000', DISPLAY: ':78' })
  const now = 1800000000000
  mock.clock(on, { now })
  let available = false
  let meterAge = 30000
  let earlyFiveHour = 43
  let lateFiveUsed = 58
  let stampVisible = true
  let ledger = 2
  const reset = '2030-03-01T00:00:00.000Z'
  const events: any[] = []
  on('session.id', () => ({ value: 'private-session-key' }))
  on('fs.stat', () => stampVisible ? { value: { kind: 'file', size: 100, mtimeMs: 125.4, isLink: false } } : { deny: 'not visible' })
  on('fs.read', (_, e) => {
    expect(e.path.endsWith('default-account-meter.json')).toBe(true)
    return { value: JSON.stringify({ accountMtimeMs: 125,
      fiveHour: { remainingPercent: earlyFiveHour, observedAt: new Date(now - meterAge).toISOString(), resetsAt: reset },
      sevenDay: { remainingPercent: 34, observedAt: new Date(now - meterAge).toISOString(), resetsAt: reset } }) }
  })
  on('session.usage', () => ({ value: { context: { window: 100 }, cost: { usd: ledger },
    rateLimits: available ? [{ kind: 'five_hour', percentUsed: lateFiveUsed, resetsAt: reset },
      { kind: 'seven_day', percentUsed: 66, resetsAt: reset }] : [] } }))
  on('fs.write', (_, e) => {
    const data = JSON.parse(e.text)
    if (data.event) events.push(data.event)
    return { value: undefined }
  })
  on('turn.start', (_, e) => ({ turnId: e.turnId }))
  on('turn.complete', () => ({ text: '' }))
  on('turn.step', async function* (_, e) {
    yield { kind: 'text', index: 0, text: 'ok' }
    return { turnId: e.turnId, index: e.index, answer: 'ok', toolUses: [], stopReason: 'end_turn',
      usage: { model: e.model, input_tokens: 2, output_tokens: 18, cache_read_input_tokens: 37662, cache_creation_input_tokens: 26473 } }
  })
  const finish = { answer: 'ok', isAborted: false, durationMs: 50, reason: 'answer' } as const
  const counts = { input_tokens: 4, output_tokens: 36, cache_read_input_tokens: 75324, cache_creation_input_tokens: 52946 }
  for (const [i, model] of ['claude-opus-5-5', 'claude-sonnet-5-5'].entries()) {
    const stream = $.turn.step({ turnId: 'one', index: i, model, messageCount: 1 })
    let value = await stream.next()
    expect(value.value.text).toBe('ok')
    while (!value.done) value = await stream.next()
  }
  available = true
  ledger = 2.125
  await $.turn.complete({ ...finish, turnId: 'one', usage: { model: 'claude-sonnet-5-5', ...counts } })
  expect(events[0].usage.quotaDelta).toEqual({ fiveHour: 1, sevenDay: 0 })
  expect(events[0].usage.quotaBaselineAgeSeconds).toEqual({ fiveHour: 30, sevenDay: 30 })
  expect(events[0].usage.sessionCostDeltaUsd).toBe(0.125)
  expect(Math.round(events[0].usage.referenceApiUsd.min * 10000000)).toBe(2103981)
  expect(Math.round(events[0].usage.referenceApiUsd.max * 10000000)).toBe(3295266)
  available = false
  meterAge = 90001
  await $.turn.start({ turnId: 'two', text: '' })
  available = true
  await $.turn.complete({ ...finish, turnId: 'two', usage: { model: 'claude-opus-5-5', ...counts } })
  expect(events[1].usage.quotaDelta).toEqual({ fiveHour: null, sevenDay: null })
  expect(events[1].usage.referenceApiUsd).toBe(null)
  stampVisible = false
  await $.turn.start({ turnId: 'three', text: '' })
  ledger += 0.25
  await $.turn.complete({ ...finish, turnId: 'three', usage: { model: 'claude-opus-5-5', ...counts } })
  expect(events[2].usage.sessionCostDeltaUsd).toBe(0.25)
  expect(events[2].usage.quotaDelta).toEqual({ fiveHour: null, sevenDay: null })
  stampVisible = true
  available = false
  meterAge = 39000
  earlyFiveHour = 56
  lateFiveUsed = 43
  await $.turn.start({ turnId: 'four', text: '' })
  available = true
  await $.turn.complete({ ...finish, turnId: 'four', usage: { model: 'claude-opus-5-5', ...counts } })
  expect(events[3].usage.quotaDelta.fiveHour).toBe(null)
  expect(events[3].usage.quotaReadings.fiveHour).toEqual({
    beforeRemainingPercent: 56, afterRemainingPercent: 57, baselineSource: 'desktop-cache'
  })
  expect(events[3].usage.quotaBaselineAgeSeconds.fiveHour).toBe(39)
})

test('an attached default Desktop can confirm its stamp without display environment variables', async ($, on) => {
  let home = '/home/guest'
  on('env.get', (_, e) => ({ value: e.name === 'HOME' ? home : undefined }))
  on('session.surfaces', () => ({ value: ['desktop'] }))
  on('session.usage', () => ({ value: { context: { window: 100 }, cost: { usd: 0.5 }, rateLimits: [] } }))
  on('fs.stat', (_, e) => {
    expect(e.path.replace(/\\/g, '/').endsWith('/run/cage-desktop/account.json')).toBe(true)
    return { value: { kind: 'file', size: 100, mtimeMs: 123, isLink: false } }
  })
  let result = await $.command.run({ command: 'xiaoke-session', args: 'usage' })
  expect(result.text.includes('标识可用')).toBe(true)
  expect(result.text.includes('USD 0.5')).toBe(true)
  home = '/home/guest/.local/share/desktop-profiles/02/home'
  result = await $.command.run({ command: 'xiaoke-session', args: 'usage' })
  expect(result.text.includes('标识缺失')).toBe(true)
})
