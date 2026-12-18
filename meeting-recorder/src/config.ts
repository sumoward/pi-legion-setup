import { z } from "zod";

export const configSchema = z.object({
  whisperModel: z.string().default("large-v3"),
  diarisationEnabled: z.boolean().default(true),
  diarisationLicense: z.boolean().default(false), // Disabled by default per requirement
  actionItemModel: z.string().default("qwen:3.5:9b"), // Local Qwen model
  wordTimestampPrecision: z.number().default(0.1),
  outputDirectory: z.string().default("./outputs"),
  watchDirectories: z.array(z.string()).default([]),
  hashDedupeEnabled: z.boolean().default(true),
  dictationPreemptMode: z.boolean().default(false),
});

export type Config = z.infer<typeof configSchema>;

// Default configuration
export const defaultConfig: Config = {
  whisperModel: "large-v3",
  diarisationEnabled: true,
  diarisationLicense: false, // Disabled as per requirement
  actionItemModel: "qwen:3.5:9b",
  wordTimestampPrecision: 0.1,
  outputDirectory: "./outputs",
  watchDirectories: [],
  hashDedupeEnabled: true,
  dictationPreemptMode: false,
};

// Get configuration from environment or defaults
export function getConfig(): Config {
  const config = defaultConfig;
  
  // Allow overriding via process.env
  if (process.env.MEETING_WHISPER_MODEL) {
    config.whisperModel = process.env.MEETING_WHISPER_MODEL as string;
  }
  
  if (process.env.MEETING_DARIATION_ENABLED !== undefined) {
    config.diarisationEnabled = process.env.MEETING_DARIATION_ENABLED === "true";
  }
  
  if (process.env.MEETING_HASH_DEDUPE_ENABLED !== undefined) {
    config.hashDedupeEnabled = process.env.MEETING_HASH_DEDUPE_ENABLED === "true";
  }
  
  return config;
}
