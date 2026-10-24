/**
 * Zero-dependency Micro Test Framework
 */

export const assert = {
    isTrue: (condition, msg) => { 
        if (!condition) throw new Error(msg || 'Expected condition to be true'); 
    },
    isFalse: (condition, msg) => { 
        if (condition) throw new Error(msg || 'Expected condition to be false'); 
    },
    equal: (actual, expected, msg) => { 
        if (actual !== expected) throw new Error(msg || `Expected "${expected}", got "${actual}"`); 
    },
    deepEqual: (actual, expected, msg) => {
        if (JSON.stringify(actual) !== JSON.stringify(expected)) {
            throw new Error(msg || `Expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
        }
    }
};

const output = document.getElementById('test-output');
let totalPassed = 0;
let totalFailed = 0;

export async function runSuite(suiteName, tests) {
    const suiteHeader = document.createElement('div');
    suiteHeader.className = 'suite';
    suiteHeader.textContent = suiteName;
    output.appendChild(suiteHeader);

    for (const [testName, testFn] of Object.entries(tests)) {
        const el = document.createElement('div');
        try {
            await testFn(); // Supports both sync and async tests
            el.className = 'pass';
            el.textContent = `✓ ${testName}`;
            totalPassed++;
        } catch (err) {
            el.className = 'fail';
            el.textContent = `✗ ${testName}`;

            const details = document.createElement('div');
            details.className = 'details';

            // Polyfill for browsers (like Firefox/Safari) that omit the error message from the stack
            let errorText = err.stack || err.message || String(err);
            if (err.message && !errorText.includes(err.message)) {
                errorText = `${err.name || 'Error'}: ${err.message}\n${errorText}`;
            }
            details.textContent = errorText;

            output.appendChild(el);
            output.appendChild(details);
            totalFailed++;
            continue;
        }
        output.appendChild(el);
    }
}

document.getElementById('btn-copy')?.addEventListener('click', async () => {
    let report = "# Test Run Report\n";
    for (const child of output.children) {
        if (child.className === 'suite') report += `\n## ${child.textContent}\n`;
        else if (child.className === 'pass') report += `✅ ${child.textContent.replace('✓ ', '')}\n`;
        else if (child.className === 'fail') report += `❌ ${child.textContent.replace('✗ ', '')}\n`;
        else if (child.className === 'details') report += `\`\`\`text\n${child.textContent}\n\`\`\`\n`;
        else if (child.className === 'summary') report += `\n**${child.textContent}**\n`;
    }
    
    try {
        await navigator.clipboard.writeText(report);
        const btn = document.getElementById('btn-copy');
        const orig = btn.textContent;
        btn.textContent = 'Copied!';
        btn.style.background = '#10b981'; // Success green
        setTimeout(() => {
            btn.textContent = orig;
            btn.style.background = '';
        }, 2000);
    } catch (e) {
        console.error("Clipboard write failed:", e);
        alert("Failed to copy. See console for details.");
    }
});

export function finishTests() {
    const summary = document.createElement('div');
    summary.className = 'summary';
    summary.style.color = totalFailed === 0 ? '#4ade80' : '#f87171';
    summary.textContent = `Final Results: ${totalPassed} passed, ${totalFailed} failed`;
    output.appendChild(summary);

    // This hidden element is useful if you hook up headless testing via Python Playwright later
    const flag = document.createElement('div');
    flag.id = 'tests-finished';
    flag.dataset.failed = totalFailed;
    flag.style.display = 'none';
    document.body.appendChild(flag);
}