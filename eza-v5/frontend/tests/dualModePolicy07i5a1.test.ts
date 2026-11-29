import { describe, expect, it } from 'vitest';

import {
  BUSINESS_ANSWER_POLICY_V1,
  FLEXIBLE_LIVE_ANSWERS_ENABLED,
  describeWorkflowMode,
  isAnswerPolicyV1,
} from '@/lib/eza/business/dualModePolicy';
import {
  computeContractHashV2,
  computeContractHashV21,
} from '@/lib/eza/mirror/journey/yansiV2ContractHash';
import {
  YANSI_PUBLICATION_CONTRACT_V21,
  isYansiV2ContractMarker,
  parseYansiV2PublicationContract,
} from '@/lib/eza/mirror/journey/yansiV2Publication';
import { parsePublishedYansi } from '@/lib/eza/mirror/journey/parsePublishedYansi';
import vectors from '../../fixtures/dual_mode_07i5a1_hash_vectors.json';

describe('07I.5A.1 Dual Mode policy + hash parity', () => {
  it('describes legacy / business / corporate without trusting clients', () => {
    expect(describeWorkflowMode(null)?.legacy).toBe(true);
    expect(describeWorkflowMode('business')).toEqual({
      publicationWorkflow: 'direct',
      answerMode: 'flexible_grounded',
      legacy: false,
    });
    expect(describeWorkflowMode('corporate')).toEqual({
      publicationWorkflow: 'reviewed',
      answerMode: 'strict_grounded',
      legacy: false,
    });
    expect(describeWorkflowMode('franchise')).toBeNull();
    expect(FLEXIBLE_LIVE_ANSWERS_ENABLED).toBe(false);
  });

  it('validates answer policy shape', () => {
    expect(
      isAnswerPolicyV1({
        schemaVersion: BUSINESS_ANSWER_POLICY_V1,
        mode: 'strict_grounded',
      })
    ).toBe(true);
    expect(
      isAnswerPolicyV1({
        schemaVersion: BUSINESS_ANSWER_POLICY_V1,
        mode: 'open_ai',
      })
    ).toBe(false);
  });

  it('matches Python golden hashes for v2 and v2.1', () => {
    const legacy = vectors.legacyOpenV2;
    expect(
      computeContractHashV2({
        nodeId: vectors.nodeId,
        publicationVersion: legacy.publicationVersion,
        responsePolicy: legacy.responsePolicy as 'open',
        contentKind: legacy.contentKind,
        manifestHash: vectors.manifestHash,
        knowledgeBundleVersionRef: legacy.knowledgeBundleVersionRef,
      })
    ).toBe(legacy.contractHash);

    const strict = vectors.v21StrictGrounded;
    const flexible = vectors.v21FlexibleGrounded;
    const hStrict = computeContractHashV21({
      nodeId: vectors.nodeId,
      publicationVersion: 1,
      responsePolicy: 'grounded',
      contentKind: 'image',
      manifestHash: vectors.manifestHash,
      knowledgeBundleVersionRef: 'kb-ref-1',
      knowledgeBundleHash: vectors.knowledgeBundleHash,
      answerPolicy: strict.answerPolicy as {
        schemaVersion: 'business-answer-policy-v1';
        mode: 'strict_grounded';
      },
    });
    const hFlex = computeContractHashV21({
      nodeId: vectors.nodeId,
      publicationVersion: 1,
      responsePolicy: 'grounded',
      contentKind: 'image',
      manifestHash: vectors.manifestHash,
      knowledgeBundleVersionRef: 'kb-ref-1',
      knowledgeBundleHash: vectors.knowledgeBundleHash,
      answerPolicy: flexible.answerPolicy as {
        schemaVersion: 'business-answer-policy-v1';
        mode: 'flexible_grounded';
      },
    });
    expect(hStrict).toBe(strict.contractHash);
    expect(hFlex).toBe(flexible.contractHash);
    expect(hStrict).not.toBe(hFlex);
  });

  it('parses v2.1 and never falls back to V1 for unknown versions', () => {
    expect(isYansiV2ContractMarker({ contractVersion: YANSI_PUBLICATION_CONTRACT_V21 })).toBe(
      true
    );
    expect(parsePublishedYansi({ contractVersion: 'yansi-publication-v9' })).toBeNull();

    const parsed = parseYansiV2PublicationContract({
      contractVersion: YANSI_PUBLICATION_CONTRACT_V21,
      nodeId: vectors.nodeId,
      responsePolicy: 'grounded',
      contentKind: 'image',
      contentManifest: {
        blocks: [
          {
            type: 'image',
            assetId: '22222222-2222-2222-2222-222222222222',
            title: 'Kiln',
            contentPath:
              '/api/business-yansi/public-media/11111111-1111-1111-1111-111111111111/22222222-2222-2222-2222-222222222222',
          },
        ],
      },
      manifestHash: vectors.manifestHash,
      contractHash: vectors.v21StrictGrounded.contractHash,
      knowledgeBundleVersionRef: 'kb-ref-1',
      knowledgeBundleHash: vectors.knowledgeBundleHash,
      answerPolicy: vectors.v21StrictGrounded.answerPolicy,
      publicationVersion: 1,
    });
    expect(parsed?.contractVersion).toBe(YANSI_PUBLICATION_CONTRACT_V21);
    if (parsed?.contractVersion === YANSI_PUBLICATION_CONTRACT_V21) {
      expect(parsed.answerPolicy.mode).toBe('strict_grounded');
    }

    expect(
      parseYansiV2PublicationContract({
        contractVersion: YANSI_PUBLICATION_CONTRACT_V21,
        nodeId: vectors.nodeId,
        responsePolicy: 'grounded',
        contentKind: 'image',
        contentManifest: {
          blocks: [
            {
              type: 'image',
              assetId: '22222222-2222-2222-2222-222222222222',
              title: 'Kiln',
              contentPath:
                '/api/business-yansi/public-media/11111111-1111-1111-1111-111111111111/22222222-2222-2222-2222-222222222222',
            },
          ],
        },
        manifestHash: vectors.manifestHash,
        contractHash: vectors.v21StrictGrounded.contractHash,
        knowledgeBundleVersionRef: 'kb-ref-1',
        knowledgeBundleHash: vectors.knowledgeBundleHash,
        publicationVersion: 1,
      })
    ).toBeNull();
  });
});
