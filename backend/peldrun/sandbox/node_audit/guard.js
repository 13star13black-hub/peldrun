// backend/peldrun/sandbox/node_audit/guard.js
//
// Auto-loaded by Node.js via NODE_OPTIONS=--require guard.js
// Provides application-level sandboxing for Node.js scripts run
// by PELDRUN agents.
//
// Same caveat as the Python sitecustomize hook: this is APPLICATION
// defense, not kernel isolation. Native addons or reflect can
// bypass. Real security requires Docker.

'use strict';

const fs = require('fs');
const path = require('path');
const child_process = require('child_process');

const WORKSPACE = process.env.PELDRUN_WORKSPACE_ROOT;
if (!WORKSPACE) {
    // No workspace configured — do not install guards.
    return;
}

const WORKSPACE_RESOLVED = path.resolve(WORKSPACE);

function inWorkspace(p) {
    if (p === null || p === undefined) return false;
    let pStr;
    try {
        if (typeof p === 'string') pStr = p;
        else if (Buffer.isBuffer(p)) pStr = p.toString();
        else if (p instanceof URL) pStr = p.pathname;
        else pStr = String(p);
    } catch { return false; }
    try {
        const resolved = path.resolve(pStr);
        return resolved === WORKSPACE_RESOLVED ||
               resolved.startsWith(WORKSPACE_RESOLVED + path.sep);
    } catch { return false; }
}

function blockIfOutside(op, p) {
    if (!inWorkspace(p)) {
        const err = new Error(
            'Node sandbox: ' + op + ' outside workspace blocked: ' + p
        );
        err.code = 'ERR_SANDBOX_ESCAPE';
        throw err;
    }
}

// Wrap fs sync + async methods.
const fsMethods = [
    'openSync', 'open', 'readFileSync', 'readFile',
    'writeFileSync', 'writeFile', 'appendFileSync', 'appendFile',
    'statSync', 'stat', 'lstatSync', 'lstat',
    'readdirSync', 'readdir', 'mkdirSync', 'mkdir',
    'unlinkSync', 'unlink', 'rmSync', 'rm', 'rmdirSync', 'rmdir',
    'renameSync', 'rename', 'copyFileSync', 'copyFile',
    'chmodSync', 'chmod', 'chownSync', 'chown',
    'accessSync', 'access', 'existsSync', 'exists',
    'realpathSync', 'realpath', 'readlinkSync', 'readlink',
    'createReadStream', 'createWriteStream',
    // [N-5 FIX] opendir and watch family were unguarded -- leaked
    // directory listings and filesystem change events outside the
    // workspace.
    'opendirSync', 'opendir',
    'watch', 'watchFile', 'unwatchFile',
];

for (const method of fsMethods) {
    if (typeof fs[method] === 'function') {
        const orig = fs[method];
        fs[method] = function (p, ...rest) {
            blockIfOutside('fs.' + method, p);
            return orig.call(this, p, ...rest);
        };
    }
}

// Wrap fs.promises methods.
if (fs.promises) {
    const promiseMethods = [
        'open', 'readFile', 'writeFile', 'appendFile',
        'stat', 'lstat', 'readdir', 'mkdir',
        'unlink', 'rm', 'rmdir', 'rename', 'copyFile',
        'chmod', 'chown', 'access', 'realpath', 'opendir',
    ];
    for (const method of promiseMethods) {
        if (typeof fs.promises[method] === 'function') {
            const orig = fs.promises[method];
            fs.promises[method] = function (p, ...rest) {
                blockIfOutside('fs.promises.' + method, p);
                return orig.call(this, p, ...rest);
            };
        }
    }
}

// Block child_process entirely.
for (const method of [
    'spawn', 'spawnSync', 'exec', 'execSync',
    'execFile', 'execFileSync', 'fork',
]) {
    if (typeof child_process[method] === 'function') {
        child_process[method] = function (...args) {
            const err = new Error(
                'Node sandbox: child_process.' + method + ' blocked'
            );
            err.code = 'ERR_SANDBOX_CHILD_PROCESS';
            throw err;
        };
    }
}
