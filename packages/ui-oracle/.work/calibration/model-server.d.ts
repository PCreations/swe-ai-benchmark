import { type PlatformClause } from '../../../oracle/dist/index.js';
type Json = Record<string, unknown>;
export interface ModelServer {
    readonly url: string;
    reset(): void;
    /** Applies a topic operation (no HTTP route) and returns the model's response. */
    applyTopicStep(step: {
        op: string;
        args: Json;
        at: string;
        tenant?: string;
        actor?: string;
        version?: string;
    }): Json;
    stop(): Promise<void>;
}
export declare function serveModel(options: {
    period: number;
    clauses?: readonly PlatformClause[];
    port?: number;
}): Promise<ModelServer>;
export {};
//# sourceMappingURL=model-server.d.ts.map