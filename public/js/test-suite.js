import { runSuite, assert, finishTests } from './test-runner.js';
import QueryCompiler from './query-compiler.js';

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
    "Loads correctly": () => {
        // QueryCompiler is exported as a singleton instance, so we don't use 'new'
        assert.isTrue(QueryCompiler !== null, "Compiler should exist");
        assert.isTrue(typeof QueryCompiler.compile === 'function', "Should expose a compile method");
    },
    // Add real compiler tests here!
    // "Compiles simple string matches": () => {
    //     const sql = QueryCompiler.compile("priority:1");
    //     assert.isTrue(sql.includes("priority = 1"));
    // }
};

// --- RUN TESTS ---

// Run immediately (module scripts are automatically deferred until HTML is parsed)
async function runAll() {
    // Run all your suites here sequentially
    await runSuite("Sanity Checks", MathExampleTests);
    await runSuite("Query Compiler", QueryCompilerTests);
    
    // Signal completion
    finishTests();
}

runAll().catch(err => {
    console.error("Test execution failed:", err);
    document.getElementById('test-output').innerHTML += `<div class="fail" style="margin-top: 20px;">Fatal Execution Error: ${err.message}</div>`;
});