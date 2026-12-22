import { readFileSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

export const CONTRACT_PATH = resolve(import.meta.dirname, '../../contracts/protocol.v1.json');
export const OUTPUT_PATH = resolve(import.meta.dirname, '../src/protocol.generated.ts');

const CHANNELS = [['/ws/chat', 'Chat'], ['/ws/voice', 'Voice']];
const DIRECTIONS = [['client_to_server', 'Client'], ['server_to_client', 'Server']];

// A keyword outside this list stops the script, so that a new one cannot be dropped from the types unnoticed.
// TypeScript has no way to say minimum, maximum, minLength or minItems; `tier` is a note about the message.
const KEYWORDS = new Set([
  'type', 'const', 'enum', 'required', 'properties', 'additionalProperties', 'items', '$ref', 'oneOf',
  'minimum', 'maximum', 'minLength', 'minItems', 'description', 'tier',
]);

const pascal = (name) => name.split(/[._]/).map((part) => part[0].toUpperCase() + part.slice(1)).join('');

const literal = (value) => (typeof value === 'string' ? `'${value.replace(/[\\']/g, '\\$&')}'` : String(value));

const doc = (schema, indent) => (schema.description
  ? `${indent}/** ${schema.description.replaceAll('*/', '* /')} */\n`
  : '');

export function generate(contract) {
  const used = new Set();

  const check = (schema, where) => {
    for (const key of Object.keys(schema)) {
      if (!KEYWORDS.has(key)) throw new Error(`${where}: unsupported schema keyword "${key}"`);
    }
  };

  const refName = (ref, where) => {
    const name = ref.replace('#/definitions/', '');
    const definition = contract.definitions[name];
    if (!definition) throw new Error(`${where}: unknown $ref ${ref}`);
    if (!used.has(name)) {
      used.add(name);
      // Walk it now so that what it refers to is emitted too.
      declare(pascal(name), definition, `definitions.${name}`);
    }
    return pascal(name);
  };

  const typeOf = (schema, indent, where) => {
    check(schema, where);
    if (schema.$ref) return refName(schema.$ref, where);
    if (schema.const !== undefined) return literal(schema.const);
    if (schema.enum) return schema.enum.map(literal).join(' | ');
    if (schema.oneOf && !schema.properties) {
      return schema.oneOf.map((branch, i) => typeOf(branch, indent, `${where}.oneOf[${i}]`)).join(' | ');
    }
    if (Array.isArray(schema.type)) {
      return schema.type.map((type) => typeOf({ ...schema, type }, indent, where)).join(' | ');
    }
    switch (schema.type) {
      case 'string': return 'string';
      case 'integer':
      case 'number': return 'number';
      case 'boolean': return 'boolean';
      case 'null': return 'null';
      case 'array': {
        const item = schema.items ? typeOf(schema.items, indent, `${where}.items`) : 'unknown';
        return item.includes(' | ') ? `(${item})[]` : `${item}[]`;
      }
      case 'object':
        return schema.properties ? objectBody(schema, indent, where) : 'Record<string, unknown>';
      default:
        throw new Error(`${where}: unsupported type ${JSON.stringify(schema.type)}`);
    }
  };

  const objectBody = (schema, indent, where) => {
    // oneOf beside properties only narrows values (chat.send: text, or attachments with empty text), which
    // TypeScript cannot express. A branch that brought a field of its own would be lost, so it is refused.
    for (const branch of schema.oneOf ?? []) {
      for (const key of [...Object.keys(branch.properties ?? {}), ...(branch.required ?? [])]) {
        if (!schema.properties[key]) throw new Error(`${where}: oneOf adds the field "${key}"`);
      }
    }
    const inner = `${indent}  `;
    const required = new Set(schema.required ?? []);
    const lines = Object.entries(schema.properties).map(([key, value]) => (
      `${doc(value, inner)}${inner}${key}${required.has(key) ? '' : '?'}: ${typeOf(value, inner, `${where}.${key}`)};\n`
    ));
    if (schema.additionalProperties === true) lines.push(`${inner}[key: string]: unknown;\n`);
    return `{\n${lines.join('')}${indent}}`;
  };

  const definitions = new Map();
  const declare = (name, schema, where) => {
    const body = typeOf(schema, '', where);
    const text = body.startsWith('{')
      ? `export interface ${name} ${body}\n`
      : `export type ${name} = ${body};\n`;
    definitions.set(name, doc(schema, '') + text);
  };

  const messages = [];
  const names = new Set();
  for (const [path, channel] of CHANNELS) {
    for (const [direction, side] of DIRECTIONS) {
      const members = Object.entries(contract.websockets[path][direction]).map(([type, schema]) => {
        const base = pascal(type);
        const name = base.startsWith(channel) ? base : channel + base;
        if (names.has(name)) throw new Error(`${path} ${type}: the name ${name} is already taken`);
        names.add(name);
        const body = typeOf(schema, '', `${path}.${type}`);
        messages.push(body.startsWith('{')
          ? `${doc(schema, '')}export interface ${name} ${body}\n`
          : `${doc(schema, '')}export type ${name} = ${body};\n`);
        return name;
      });
      messages.push(`/** ${path}, ${direction.replaceAll('_', ' ')}. */\n`
        + `export type ${channel}${side}Message =\n${members.map((name) => `  | ${name}`).join('\n')};\n`);
    }
  }

  // In the contract's order, so that adding a use of a definition does not move it.
  const ordered = Object.keys(contract.definitions).filter((name) => used.has(name)).map((name) => definitions.get(pascal(name)));

  return [
    '// 由脚本生成，别手改。Generated from contracts/protocol.v1.json by scripts/gen-protocol-types.mjs.\n'
    + '// To update, run `npm run gen:protocol` in desktop/.\n',
    ...ordered,
    ...messages,
  ].join('\n');
}

export const generateFromDisk = () => generate(JSON.parse(readFileSync(CONTRACT_PATH, 'utf8')));

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  writeFileSync(OUTPUT_PATH, generateFromDisk());
  console.log(`Wrote ${OUTPUT_PATH}`);
}
