// stages.js — 人物适配层：把旧调用签名（armL/armR/legL/wristL...）接到 rig2.Actor 上
//
// 早期版本的宿舍 / 教室布景与 waker / mateSeated / sleeper 等人物已删除（那是上一部片子的布景，
// 本片没用过）。现在全片只有一种人物：rig2.Actor（IK + 手锚点 + 姿态库 + 关节限位 + 次级运动）。
import { C } from './lib.js';
import { Actor } from './rig2.js';

/**
 * 站姿人物（可逐帧驱动）。
 *   · scale / y：旧身高 336（腿 112），新身高 301（腿 126）→ 放大 1.11 补回画面存在感，
 *                同时把 y 往上提，让脚仍落在原来的地面线上
 *   · wristL / wristR：旧版是「手绝对角，0 = 向下」，与 rig2 的 handAbs 同口径，直接透传
 *   · t：场景内秒 —— 传了才启用次级运动弹簧（见 rig2 SPRING）
 */
export function stander(o = {}) {
  const a = Actor({ ...o, shirt: o.shirt ?? C.yellow, pants: o.pants ?? '#3d4a66' });
  const api = {
    node: a.node,
    hand: a.hand,
    anchor: a.anchor,
    attach: a.attach,
    detach: a.detach,
    reach: a.reach,
    probe: a.probe,
    set(p = {}) {
      const scale = p.scale ?? o.s ?? 1;
      const q = { ...p };
      q.scale = scale * 1.11;
      q.y = (p.y ?? 0) - 28 * scale;
      if (p.wristL !== undefined) q.handAbsL = p.wristL;
      if (p.wristR !== undefined) q.handAbsR = p.wristR;
      delete q.wristL; delete q.wristR;
      a.set(q);
      return api;
    }
  };
  return api;
}