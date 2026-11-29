/**
 * Canonical Yansı V2 / V2.1 contract-hash helpers for parity tests.
 *
 * Backend remains hash authority. These helpers must match
 * `backend.services.mirror_network.yansi_v2_contract` seal payloads byte-for-byte.
 */

import { createHash } from 'node:crypto';

import {
  YANSI_PUBLICATION_CONTRACT_V2,
  YANSI_PUBLICATION_CONTRACT_V21,
  type BusinessAnswerPolicySeal,
} from './yansiV2Publication';

function sortKeysDeep(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map(sortKeysDeep);
  }
  if (value && typeof value === 'object') {
    const row = value as Record<string, unknown>;
    const out: Record<string, unknown> = {};
    for (const key of Object.keys(row).sort()) {
      out[key] = sortKeysDeep(row[key]);
    }
    return out;
  }
  return value;
}

/** Match Python: json.dumps(..., sort_keys=True, separators=(',', ':'), ensure_ascii=False). */
export function pyCanonicalJson(value: unknown): string {
  return JSON.stringify(sortKeysDeep(value));
}

export function digestText(text: string): string {
  return createHash('sha256').update(text, 'utf8').digest('hex');
}

export type ContractSealV2Input = {
  nodeId: string;
  publicationVersion: number;
  responsePolicy: 'open' | 'grounded';
  contentKind: string;
  manifestHash: string;
  knowledgeBundleVersionRef: string | null;
};

export type ContractSealV21Input = ContractSealV2Input & {
  knowledgeBundleHash: string | null;
  answerPolicy: BusinessAnswerPolicySeal;
};

export function contractSealPayloadV2(input: ContractSealV2Input): Record<string, unknown> {
  return {
    nodeId: String(input.nodeId).toLowerCase(),
    publicationVersion: input.publicationVersion,
    responsePolicy: input.responsePolicy,
    contentKind: input.contentKind,
    manifestHash: input.manifestHash,
    knowledgeBundleVersionRef: input.knowledgeBundleVersionRef,
  };
}

export function contractSealPayloadV21(input: ContractSealV21Input): Record<string, unknown> {
  return {
    contractVersion: YANSI_PUBLICATION_CONTRACT_V21,
    nodeId: String(input.nodeId).toLowerCase(),
    publicationVersion: input.publicationVersion,
    responsePolicy: input.responsePolicy,
    contentKind: input.contentKind,
    manifestHash: input.manifestHash,
    knowledgeBundleVersionRef: input.knowledgeBundleVersionRef,
    knowledgeBundleHash:
      input.knowledgeBundleHash == null ? null : String(input.knowledgeBundleHash).toLowerCase(),
    answerPolicy: {
      schemaVersion: input.answerPolicy.schemaVersion,
      mode: input.answerPolicy.mode,
    },
  };
}

export function computeContractHashV2(input: ContractSealV2Input): string {
  return digestText(pyCanonicalJson(contractSealPayloadV2(input)));
}

export function computeContractHashV21(input: ContractSealV21Input): string {
  return digestText(pyCanonicalJson(contractSealPayloadV21(input)));
}

export const YANSI_V2_HASH_CONTRACT = YANSI_PUBLICATION_CONTRACT_V2;
export const YANSI_V21_HASH_CONTRACT = YANSI_PUBLICATION_CONTRACT_V21;
