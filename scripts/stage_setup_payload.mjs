import { createHash } from 'node:crypto';
import { cpSync, existsSync, mkdirSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const scriptDirectory = dirname(fileURLToPath(import.meta.url));
const projectRoot = resolve(scriptDirectory, '..');
const payloadRoot = join(projectRoot, 'manager-app', 'src-tauri', 'resources', 'payload');

const excludedNames = new Set([
  '.git',
  '.venv',
  '__pycache__',
  'automation_evidence',
  'build',
  'chrome_data',
  'dist',
  'node_modules',
  'reports',
  'staging',
  'target',
  'venv',
  'test_fb_typing.py',
  'test_human_input.py',
  'test_human_typing.py',
  'test_vision.py',
]);

const shouldCopy = (source) => {
  const name = source.split(/[\\/]/).pop() ?? '';
  if (excludedNames.has(name)) return false;
  if (/^(?:app\.sqlite3|pre-db-backup-|db-restore-|\.database-restore-pending|run_context.*\.json$|\.?(?:db-migration-report)(?:[.-]|$))/.test(name)
      || name === 'db-backups' || name.endsWith('.migrated')) return false;
  return !name.endsWith('.pyc') && !name.endsWith('.log') && !name.endsWith('.pth');
};

rmSync(payloadRoot, { recursive: true, force: true });
mkdirSync(payloadRoot, { recursive: true });
writeFileSync(join(payloadRoot, '.gitkeep'), '');

const entries = [
  'install.sh',
  'VERSION',
  'automation',
  'backend',
  'container',
  'scripts/build_container.sh',
  'scripts/copy_runtime_payload.sh',
  'scripts/run_profile.sh',
];

for (const entry of entries) {
  const source = join(projectRoot, entry);
  if (!existsSync(source)) throw new Error(`Required setup payload is missing: ${entry}`);
  cpSync(source, join(payloadRoot, entry), { recursive: true, filter: shouldCopy });
}

// Everything install.sh turns into system packages, the Python environment, OCR models or the
// browser image. A release that leaves these unchanged only ships code, which the desktop copies on
// every start, so it needs no Setup and repair run. Anything not listed here must not affect them.
const runtimeDependencyInputs = [
  'install.sh',
  'automation/requirements.txt',
  'backend/requirements.txt',
  'automation/bootstrap_python_runtime.py',
  'automation/bootstrap_torch_runtime.py',
  'automation/bootstrap_paddle_runtime.py',
  'automation/bootstrap_ocr_models.py',
  'automation/engine/ocr_reader.py',
  'container',
  'scripts/build_container.sh',
];

const filesUnder = (path) => (statSync(path).isDirectory()
  ? readdirSync(path).sort().flatMap((name) => filesUnder(join(path, name)))
  : [path]);

const dependencyHash = createHash('sha256');
for (const input of runtimeDependencyInputs) {
  const source = join(projectRoot, input);
  if (!existsSync(source)) throw new Error(`Runtime dependency input is missing: ${input}`);
  for (const file of filesUnder(source).filter(shouldCopy)) {
    dependencyHash.update(relative(projectRoot, file).replaceAll('\\', '/')).update('\0');
    dependencyHash.update(readFileSync(file)).update('\0');
  }
}
writeFileSync(join(payloadRoot, 'RUNTIME_DEPENDENCIES'), `sha256:${dependencyHash.digest('hex')}\n`);

console.log(`Staged desktop setup payload at ${payloadRoot}`);
