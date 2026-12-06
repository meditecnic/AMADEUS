// Fails unless every dev-mock scenario was opened by a journey in the run that just finished (npm run test:journeys).
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

const desktop = join(import.meta.dirname, '..', '..');
const scenarioDir = join(desktop, 'src', 'dev-mock', 'scenarios');
const logDir = join(desktop, 'test-results', 'journey-scenarios');

const scenarios = readdirSync(scenarioDir).filter((file) => file.endsWith('.json')).map((file) => file.slice(0, -5)).sort();
const visited = new Set(existsSync(logDir)
  ? readdirSync(logDir).map((file) => JSON.parse(readFileSync(join(logDir, file), 'utf8')).scenario)
  : []);
const missing = scenarios.filter((name) => !visited.has(name));
if (missing.length) {
  console.error(`No journey opened these dev-mock scenarios: ${missing.join(', ')}`);
  process.exit(1);
}
console.log(`Journey coverage: ${scenarios.length}/${scenarios.length} dev-mock scenarios opened.`);
