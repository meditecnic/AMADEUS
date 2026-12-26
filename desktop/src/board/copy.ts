import { solve, type Load, type Plan } from './solve'

export const words = {
  undo: '撤销上一步', partial: '还有条件没写完', start: '开始', latest: '最迟开始', due: '最迟到达',
  invalid: '条件有误，暂时算不了。', conflict: '先后顺序对不上。', blocked: '条件变了，先保留刚才那版。',
  drag: '左右拖动，或用方向键微调。按住 Shift 加快。', change: '试算',
  limit: { g: '限重', ml: '容量', fen: '预算' },
  unknown: (name: string) => name + '还没定。',
  inside: '计入', outside: '移出', fixed: '固定', each: '每人', early: '提前',
  min: '分钟', arrival: '到达', ref: '随消息带上这版', cancel: '取消引用',
  save: '留作图纸', back: '回看', question: '那这样呢？',
  people: (n: number) => n + ' 人',
}

export function clock(value: number) {
  const day = Math.floor(value / 1440)
  const n = value - day * 1440
  const pad = (x: number) => String(x).padStart(2, '0')
  const prefix = day === 0 ? '' : day === 1 ? '次日 ' : day === -1 ? '前日 ' : day + '天 '
  return prefix + pad(Math.floor(n / 60)) + ':' + pad(n % 60)
}

export function quantity(n: number, unit: Load['unit']) {
  if (unit === 'fen') return '¥' + (n / 100).toFixed(2)
  return String(n / 1000) + (unit === 'g' ? ' kg' : ' L')
}

export function summary(plan: Plan) {
  const r = solve(plan)
  switch (r.kind) {
    case 'missing': return words.unknown(r.name)
    case 'invalid': case 'conflict': return words[r.kind]
    case 'time':
      if (plan.kind === 'time' && plan.start === undefined) return words.latest + ' ' + clock(r.start)
      return clock(r.end) + ' 到，' + (r.slack === 0 ? '正好踩点' :
        (r.slack < 0 ? '晚 ' : '还剩 ') + Math.abs(r.slack) + ' 分钟')
    case 'load': {
      if (plan.kind !== 'load') return ''
      return quantity(r.total, plan.unit) + (r.slack === 0 ? '，刚好' :
        (r.slack < 0 ? '，超出 ' : '，还剩 ') + quantity(Math.abs(r.slack), plan.unit))
    }
  }
}
