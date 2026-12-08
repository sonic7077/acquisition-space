import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

function plan(line, beat, times) {
  const story = {
    phrase(index, cue) {
      assert.equal(index, line.i);
      if (!Object.hasOwn(times, cue)) throw new Error('Phrase has no timing');
      return times[cue];
    },
  };
  const scope = { window: {}, story, line, beat };
  const source = readFileSync(new URL('clay_beats.js', import.meta.url), 'utf8');
  return JSON.parse(JSON.stringify(runInNewContext(`${source}\nplanClayLine(story, line, [beat]);`, scope)));
}

test('comparison uses distinct spoken subjects and cues on the spoken timeline', () => {
  const text = '先分清是预算，还是医疗保障。';
  const line = { i: 1, start: 0.5, end: 4, text };
  const beat = { kind: 'compare', motif: 'money', cue: '预算', start: 0.5, end: 4 };
  const result = plan(line, beat, { 预算: 1.4, 医疗: 3.1 });
  assert.equal(result.kind, 'compare');
  assert.deepEqual(result.reveals, [
    { at: 1.4, motif: 'money', term: '预算', motion: 'slide' },
    { at: 3.1, motif: 'health', term: '医疗', motion: 'slide' },
  ]);
});

test('comparison drops the introductory topic when it is separate from both options', () => {
  const line = { i: 1, start: 0, end: 4, text: '买保险，到底算消费还是投资？' };
  const beat = { kind: 'compare', motif: 'shield', cue: '保险', start: 0, end: 4 };
  const result = plan(line, beat, { 保险: .4, 消费: 1.4, 投资: 2.8 });
  assert.deepEqual(result.reveals.map(({ term }) => term), ['消费', '投资']);
});

test('number beat displays the exact stated amount at its word time', () => {
  const line = { i: 3, start: 2, end: 6, text: '年保费实际是1.25万元。' };
  const beat = { kind: 'number', motif: 'money', cue: '保费', start: 2, end: 6 };
  const result = plan(line, beat, { 保费: 2.4, '1.25万元': 4.2 });
  assert.deepEqual(result.reveals, [{ at: 4.2, motif: 'money', term: '1.25万元', motion: 'drop' }]);
});

test('steps perform the corresponding narrated action with its own prop', () => {
  const line = { i: 4, start: 7, end: 9.5, text: '先核对保单，再记录医院地址。' };
  const beat = { kind: 'steps', motif: 'document', cue: '保单', start: 7, end: 9.5 };
  const result = plan(line, beat, { 先: 7, 保单: 7.5, 再: 8.1, 医院: 8.8 });
  assert.deepEqual(result.reveals, [
    { at: 7.5, motif: 'document', term: '保单', motion: 'drop' },
    { at: 8.8, motif: 'health', term: '医院', motion: 'hop' },
  ]);
});

test('an unrelated cue or number never enters an illustration', () => {
  const line = { i: 5, start: 9, end: 11, text: '核对医院地址。' };
  const beat = { kind: 'number', motif: 'money', cue: '99万元', start: 1, end: 6 };
  const result = plan(line, beat, { 医院: 9.6 });
  assert.equal(result.kind, 'scene');
  assert.deepEqual(result.reveals, [{ at: 9.6, motif: 'health', term: '医院', motion: 'drop' }]);
});

test('regeneration can emphasize an exact spoken term instead of the default cue', () => {
  const line = { i: 5, start: 9, end: 12, text: '保险里面要核对责任免除。', emphasis: ['责任免除'] };
  const beat = { kind: 'scene', motif: 'shield', cue: '保险', start: 9, end: 12 };
  const result = plan(line, beat, { 保险: 9.1, 责任免除: 11.4 });
  assert.deepEqual(result.reveals, [{ at: 11.4, motif: 'shield', term: '责任免除', motion: 'drop' }]);
});
