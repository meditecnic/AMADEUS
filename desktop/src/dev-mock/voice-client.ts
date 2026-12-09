import type { Transcriber } from '../workstation/composer/voice';

/*
 * The dev-mock's stand-in transcriber (design session 12-09): it does not listen to anything. After a short pause it
 * "hears" one of a few lines in small pieces, the way a streaming recogniser would hand them over, so the listening
 * effect has words to lift out of the sound. Never bundled in a build (workstation/composer/voice.ts).
 */

const LINES = [
  ['帮我', '查一下', '最近', '关于', '时间晶体', '的', '报道'],
  ['把', '昨晚', '的', '读数', '整理成', '表格'],
  ['写个', '脚本', '找出', '日志里', '读数', '跳变', '的', '行'],
];
let next = 0;

export const devTranscriber: Transcriber = {
  start(onText) {
    const pieces = LINES[next % LINES.length];
    next += 1;
    const timers: number[] = [];
    let at = 900;
    pieces.forEach((piece) => {
      at += 260 + piece.length * 90;
      timers.push(window.setTimeout(() => onText(piece), at));
    });
    return () => timers.forEach((timer) => window.clearTimeout(timer));
  },
};
