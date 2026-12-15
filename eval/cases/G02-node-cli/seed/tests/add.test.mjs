import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';

test('adds two integers', () => {
  const out = execFileSync(process.execPath, ['add.js', '2', '3'], { encoding: 'utf8' });
  assert.equal(out.trim(), '5');
});

test('rejects missing arguments', () => {
  assert.throws(() => {
    execFileSync(process.execPath, ['add.js'], { encoding: 'utf8', stdio: 'pipe' });
  });
});
