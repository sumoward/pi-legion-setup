/**
 * Configuration module for meeting recorder
 */

export interface Config {
  whisperModel: string;
  diarisationEnabled: boolean;
  diarisationLicense: boolean;
  actionItemModel: string;
  wordTimestampPrecision: number;
  outputDirectory: string;
  watchDirectories: string[];
  hashDedupeEnabled: boolean;
  dictationPreemptMode: boolean;
}

export const defaultConfig: Config = {
  whisperModel: "large-v3",
  diarisationEnabled: false,
  diarisationLicense: false,
  actionItemModel: "qwen:3.5:9b",
  wordTimestampPrecision: 2,
  outputDirectory: "./outputs",
  watchDirectories: [],
  hashDedupeEnabled: false,
  dictationPreemptMode: false,
};

let currentConfig: Config = defaultConfig;

export function getConfig(): Config {
  return currentConfig;
}

export function resetConfig(config: Partial<Config>): void {
  Object.assign(currentConfig, config);
}
