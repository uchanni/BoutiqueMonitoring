// Run from the project root with Node 20+, Playwright and Google Chrome.
const {capturePath} = require('./capture_path.cjs');
capturePath('e3').catch(error=>{console.error(error);process.exitCode=1;});
