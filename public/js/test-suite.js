import { runSuite, assert, finishTests } from './test-runner.js';
import { QueryCompiler } from './query-compiler.js';

// --- DEFINE SUITES ---

const MathExampleTests = {
    "Basic addition works": () => {
        assert.equal(1 + 1, 2);
    },
    "Deep equality works for objects": () => {
        assert.deepEqual({ a: 1 }, { a: 1 });
    }
};

const QueryCompilerTests = {
    "Instantiates correctly": () => {
        const qc = new QueryCompiler();
        assert.isTrue(qc !== null, "Compiler should exist");
    },
    // Add real compiler tests here!
    // "Compiles simple string matches": () => {
    //     const qc = new QueryCompiler();
    //     const sql = qc.compile("priority:1");
    //     assert.isTrue(sql.includes("priority = 1"));
    // }
};

// --- RUN TESTS ---

window.addEventListener('DOMContentLoaded', async () => {
    
    // Run all your suites here sequentially
    await runSuite("Sanity Checks", MathExampleTests);
    await runSuite("Query Compiler", QueryCompilerTests);
    
    // Signal completion
    finishTests();
});