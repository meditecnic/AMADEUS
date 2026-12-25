/*
 * The arithmetic of a working sheet, as in backend/app/domain/working.py: a number you drag has to move the answer while
 * you drag it. contracts/working.cases.json holds the two to each other.
 */

export class Stopped extends Error {
  /** waiting: nothing is wrong, a line is still empty. */
  constructor(why: string, readonly waiting = false) { super(why); }
}

type Of = Record<string, number>;
interface Amount { size: number; of: Of }
export type Figures = Record<string, [number | null, string]>;

const J = { 克: 1, 米: 2, 秒: -2 };
const W = { 克: 1, 米: 2, 秒: -3 };
const NAMES: Array<[string, number, Of]> = [
  ['秒 s', 1, { 秒: 1 }], ['分 分钟 min', 60, { 秒: 1 }], ['小时 时 h', 3600, { 秒: 1 }], ['天 日 d', 86400, { 秒: 1 }],
  ['周 星期', 604800, { 秒: 1 }], ['月 个月', 2629800, { 秒: 1 }], ['年', 31557600, { 秒: 1 }],
  ['毫克 mg', 1e-3, { 克: 1 }], ['克 g', 1, { 克: 1 }], ['两', 50, { 克: 1 }], ['斤', 500, { 克: 1 }], ['公斤 千克 kg', 1e3, { 克: 1 }], ['吨 t', 1e6, { 克: 1 }],
  ['微米 μm um', 1e-6, { 米: 1 }], ['毫米 mm', 1e-3, { 米: 1 }], ['厘米 cm', 1e-2, { 米: 1 }], ['米 m', 1, { 米: 1 }], ['公里 千米 km', 1e3, { 米: 1 }],
  ['平方厘米', 1e-4, { 米: 2 }], ['平方米 平米', 1, { 米: 2 }], ['亩', 2000 / 3, { 米: 2 }], ['平方公里 平方千米', 1e6, { 米: 2 }],
  ['毫升 ml mL', 1e-6, { 米: 3 }], ['立方厘米', 1e-6, { 米: 3 }], ['升 l L', 1e-3, { 米: 3 }], ['立方米 方', 1, { 米: 3 }],
  ['焦 焦耳 J', 1e3, J], ['千焦 kJ', 1e6, J], ['千卡 大卡 kcal', 4.184e6, J], ['度 千瓦时 kWh', 3.6e9, J], ['瓦 W', 1e3, W], ['千瓦 kW', 1e6, W],
  ['元 块 块钱', 1, { 元: 1 }], ['% ％', 0.01, {}], ['倍 1', 1, {}],
];
const UNITS = new Map<string, Amount>(NAMES.flatMap(([names, size, of]) => names.split(' ').map((name) => [name, { size, of }] as const)));
const MANY: Record<string, number> = { 千: 1e3, 万: 1e4, 亿: 1e8 };
const POWER: Record<string, number> = { '²': 2, '³': 3 };

function times(a: Amount, b: Amount, sign = 1): Amount {
  const of = { ...a.of };
  for (const [name, power] of Object.entries(b.of)) {
    of[name] = (of[name] ?? 0) + sign * power;
    if (!of[name]) delete of[name];
  }
  return { size: sign > 0 ? a.size * b.size : a.size / b.size, of };
}

function one(word: string): Amount {
  const known = UNITS.get(word);
  if (known) return known;
  const chars = [...word];
  const base = UNITS.get(chars.slice(0, -1).join(''));
  const power = POWER[chars[chars.length - 1]];
  if (base && power) return Array.from({ length: power }, () => base).reduce((all, next) => times(all, next), { size: 1, of: {} });
  if (MANY[chars[0]]) return times({ size: MANY[chars[0]], of: {} }, chars.length > 1 ? one(chars.slice(1).join('')) : { size: 1, of: {} });
  return { size: 1, of: { [word]: 1 } };
}

function unit(text: string): Amount {
  let total: Amount = { size: 1, of: {} };
  text.trim().split(/[/／每]/).forEach((part, place) => {
    for (const word of part.split(/[·*×]/)) if (word.trim()) total = times(total, one(word.trim()), place ? -1 : 1);
  });
  return total;
}

const sorted = (of: Of) => Object.entries(of).sort(([a], [b]) => (a < b ? -1 : 1));
const alike = (a: Of, b: Of) => JSON.stringify(sorted(a)) === JSON.stringify(sorted(b));

function spell({ of }: Amount): string {
  const names = sorted(of);
  if (!names.length) return '没有单位';
  const over = names.flatMap(([name, power]) => Array<string>(Math.max(0, power)).fill(name)).join('·');
  return (over || '1') + names.flatMap(([name, power]) => Array<string>(Math.max(0, -power)).fill(`/${name}`)).join('');
}

const SAME: Record<string, string> = { '×': '*', '÷': '/', '（': '(', '）': ')' };
type Word = { name: string } | { number: number } | { sign: string };

function wordsOf(formula: string, names: string[]): Word[] {
  const longest = [...names].sort((a, b) => b.length - a.length);
  const found: Word[] = [];
  let rest = formula.trimStart();
  while (rest) {
    const name = longest.find((each) => rest.startsWith(each));
    const token = name ? null : /^(?:(\d+(?:\.\d+)?)|([-+*/()×÷（）π]))/.exec(rest);
    if (name) found.push({ name });
    else if (token) found.push(token[1] ? { number: Number(token[1]) } : { sign: SAME[token[2]] ?? token[2] });
    else throw new Stopped(`没有「${rest.split(/[-+*/()×÷（）\s]/)[0].slice(0, 16)}」这一行`);
    rest = rest.slice(name ? name.length : token![0].length).trimStart();
  }
  return found;
}

/** What the formula comes to, in the unit wanted. */
export function workOut(formula: string, lines: Figures, wanted: string): number {
  const words = wordsOf(formula, Object.keys(lines));
  let at = 0;
  const sign = (...signs: string[]): string | null => {
    const word = words[at];
    if (!word || !('sign' in word) || !signs.includes(word.sign)) return null;
    at += 1;
    return word.sign;
  };
  const single = (): Amount => {
    if (sign('(')) {
      const found = sum();
      if (!sign(')')) throw new Stopped('算式少了半个括号');
      return found;
    }
    if (sign('π')) return { size: Math.PI, of: {} };
    const word = words[at];
    if (!word || 'sign' in word) throw new Stopped('算式没写完');
    at += 1;
    if ('number' in word) return { size: word.number, of: {} };
    const [value, of] = lines[word.name];
    if (value === null) throw new Stopped(`「${word.name}」还空着`, true);
    return times({ size: value, of: {} }, unit(of));
  };
  const product = (): Amount => {
    let found = single();
    for (let which = sign('*', '/'); which; which = sign('*', '/')) {
      const other = single();
      if (which === '/' && !other.size) throw new Stopped('除以零了');
      found = times(found, other, which === '*' ? 1 : -1);
    }
    return found;
  };
  function sum(): Amount {
    let found = product();
    for (let which = sign('+', '-'); which; which = sign('+', '-')) {
      const other = product();
      if (!alike(found.of, other.of)) throw new Stopped(`「${spell(found)}」和「${spell(other)}」不能相加减`);
      found = { size: found.size + (which === '+' ? other.size : -other.size), of: found.of };
    }
    return found;
  }
  const found = sum();
  if (at < words.length) throw new Stopped('算式里有连不上的地方');
  const asked = unit(wanted);
  if (!alike(asked.of, found.of)) throw new Stopped(`单位对不上：算出来是「${spell(found)}」，要的是「${spell(asked)}」`);
  const answer = found.size / asked.size;
  if (!Number.isFinite(answer) || answer <= 0) throw new Stopped('算出来不是一个正数');
  // The last digits are only what floating point leaves over.
  return Number(answer.toPrecision(12));
}

export type Who = 'you' | 'her';

/** Whose guess is fewer times off: twice too much is as far as half. */
export function nearer(yours: number, hers: number, answer: number): Who | 'even' {
  const [you, she] = [yours, hers].map((guess) => Math.abs(Math.log(guess / answer)));
  if (Math.abs(you - she) <= 1e-9 * Math.max(1, you, she)) return 'even';
  return you < she ? 'you' : 'her';
}
