import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

import { parseYansiV2AnswerResponse } from '@/lib/eza/mirror/journey/answerYansiV2Public';

describe('08A.6 public V2.1 attribution contract', () => {
  it('parses answerPolicyMode and public-safe flexible segments', () => {
    const parsed = parseYansiV2AnswerResponse(
      {
        slug: 'bilign',
        publicationVersion: 2,
        assistant_answer: 'Yanıt',
        answerPolicyMode: 'flexible_grounded',
        status: 'answered',
        segments: [
          {
            kind: 'brand',
            text: 'Marka kaynağına göre yanıt',
            attribution: 'Marka tarafından sağlanan bilgi',
          },
        ],
        sources: [],
      },
      2
    );
    expect(parsed.ok).toBe(true);
    if (!parsed.ok) return;
    expect(parsed.answerPolicyMode).toBe('flexible_grounded');
    expect(parsed.segments?.[0]?.kind).toBe('brand');
    expect(parsed.appendToLiveHistory).toBe(true);
  });

  it('keeps desktop experience wired to answer policy and attribution data attributes', () => {
    const deskSrc = readFileSync(
      resolve(process.cwd(), 'components/mirror-landing/YansiDesktopExperience.tsx'),
      'utf8'
    );
    expect(deskSrc).toContain('data-yansi-answer-policy-mode');
    expect(deskSrc).toContain('data-yansi-attribution-kind');
    expect(deskSrc).toContain('answerPolicyMode');
    expect(deskSrc).toContain('FlexibleAnswerAttribution');
  });
});
