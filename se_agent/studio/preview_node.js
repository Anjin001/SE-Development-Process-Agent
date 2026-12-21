// Desktop preview only. Keep the project's own request handler and entry file.
// A loopback port is assigned by the OS, including for projects that ignore PORT.
'use strict';
const http = require('node:http');
const listen = http.Server.prototype.listen;
http.Server.prototype.listen = function (...args) {
  const cb = typeof args.at(-1) === 'function' ? args.at(-1) : undefined;
  const ready = () => {
    const addr = this.address();
    if (addr && addr.address === '127.0.0.1') {
      process.stdout.write('\nSE_AGENT_PREVIEW_PORT=' + addr.port + '\n');
    }
  };
  this.once('listening', ready);
  return cb ? listen.call(this, 0, '127.0.0.1', cb) : listen.call(this, 0, '127.0.0.1');
};
