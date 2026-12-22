// @vitest-environment node
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { OUTPUT_PATH, generate, generateFromDisk } from './gen-protocol-types.mjs';

describe('WebSocket message types generated from the contract', () => {
  it('the committed file matches contracts/protocol.v1.json', () => {
    // A checkout has CRLF line endings (.gitattributes); the script writes LF.
    const committed = readFileSync(OUTPUT_PATH, 'utf8').replaceAll('\r\n', '\n');
    expect(committed, 'src/protocol.generated.ts is out of date: run `npm run gen:protocol` in desktop/')
      .toBe(generateFromDisk());
  });

  const contractWith = (message) => ({
    definitions: {},
    websockets: {
      '/ws/chat': { client_to_server: { probe: message }, server_to_client: {} },
      '/ws/voice': { client_to_server: {}, server_to_client: {} },
    },
  });

  it('stops on a schema keyword it cannot turn into a type', () => {
    expect(() => generate(contractWith({ type: 'object', properties: { a: { type: 'string', pattern: 'x' } } })))
      .toThrow('unsupported schema keyword "pattern"');
  });

  it('stops when a oneOf branch brings a field the message does not list', () => {
    expect(() => generate(contractWith({ type: 'object', properties: {}, oneOf: [{ required: ['extra'] }] })))
      .toThrow('oneOf adds the field "extra"');
  });
});
