import type { NormalizedTestCase } from './LocalTestRunner';

export interface SubjectLoadIssue {
	test: NormalizedTestCase;
	count: number;
}

export function findSubjectLoadIssues(tests: NormalizedTestCase[]): SubjectLoadIssue[] {
	const issues = new Map<string, SubjectLoadIssue>();
	for (const test of tests) {
		if (test.status !== 'failed' || test.failureKind !== 'subject_load') {
			continue;
		}

		const key = JSON.stringify([test.message, test.sourcePath, test.sourceLine]);
		const issue = issues.get(key);
		if (issue) {
			issue.count += 1;
		} else {
			issues.set(key, { test, count: 1 });
		}
	}

	// Stable sorting preserves test order when the count and location tie.
	return [...issues.values()].sort((first, second) =>
		second.count - first.count
		|| Number(hasLocation(second.test)) - Number(hasLocation(first.test)),
	);
}

function hasLocation(test: NormalizedTestCase): boolean {
	return Boolean(test.sourcePath && test.sourceLine);
}
