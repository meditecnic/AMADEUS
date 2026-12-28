import type { Plan } from './solve'

export const examples: Record<string, { request: string; line: string; plan: Plan }> = {
  train: {
    request: '21:33 散场，末班车 21:50。走到车站要 14 分钟，还想排十分钟队买周边。',
    line: '走到车站那段，我可没打算让你跑。',
    plan: { kind: 'time', start: 1293, deadline: 1310, event: '末班车', steps: [
      { id: 'queue', name: '排队', minutes: 10 },
      { id: 'walk', name: '步行', minutes: 14, after: ['queue'] },
    ] },
  },
  bag: {
    request: '背包限重 8 公斤，其他东西 5.6，相机 1.3，长镜头 1.2，短镜头 0.4。相机我想带。',
    line: '那就先给相机留个位置。你想拍什么？',
    plan: { kind: 'load', unit: 'g', limit: 8000, items: [
      { id: 'other', name: '其他行李', amount: 5600, fixed: true },
      { id: 'camera', name: '相机', amount: 1300 },
      { id: 'long', name: '长镜头', amount: 1200 },
      { id: 'short', name: '短镜头', amount: 400 },
    ] },
  },
}
