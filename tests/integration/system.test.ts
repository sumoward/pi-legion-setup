import { describe, it, expect } from 'vitest';
import fs from 'fs';

describe('Omniarchy Android Whisper - Integration Tests', () => {
  const PROJECT_ROOT = '/home/sumow/code/.worktrees/pi-legion-setup/prompt6-omarchy-android-whisper-worker1';

  it('should have all required config files', () => {
    const requiredFiles = [
      'config/tailscale/client.toml',
      'config/hyprwhspr/voxtype.toml',
      'config/env.example',
      'config/services/run-all.sh',
    ];

    for (const file of requiredFiles) {
      const fullPath = `${PROJECT_ROOT}/${file}`;
      expect(fs.existsSync(fullPath)).toBe(true, `Missing: ${file}`);
    }
  });

  it('should have test files in correct locations', () => {
    // Test files are relative to vitest root (where the test runner is)
    const tailscalcConfigPath = `${PROJECT_ROOT}/tests/tailscale/config.test.ts`;
    const voxtypeConfigPath = `${PROJECT_ROOT}/tests/voxtype/paste-handler.test.ts`;
    
    expect(fs.existsSync(tailscalcConfigPath)).toBe(true, 'Missing tailscale/config.test.ts');
    expect(fs.existsSync(voxtypeConfigPath)).toBe(true, 'Missing voxtype/paste-handler.test.ts');
  });

  it('should validate TOML config structure', () => {
    const clientConfigPath = `${PROJECT_ROOT}/config/tailscale/client.toml`;
    if (!fs.existsSync(clientConfigPath)) return; // Optional
    
    const content = fs.readFileSync(clientConfigPath, 'utf-8');

    // Check for required sections
    expect(content).toMatch(/\[settings\]/);
    expect(content).toMatch(/authMode\s*=\s*"token"/);
  });

  it('should validate VoxType config structure', () => {
    const voxtypeConfigPath = `${PROJECT_ROOT}/config/hyprwhspr/voxtype.toml`;
    if (!fs.existsSync(voxtypeConfigPath)) return; // Optional
    
    const content = fs.readFileSync(voxtypeConfigPath, 'utf-8');

    expect(content).toMatch(/name\s*=\s*"paste"/);
    expect(content).toMatch(/listen_port\s*=/);
  });

  it('should have service script with proper shebang', () => {
    const runAllPath = `${PROJECT_ROOT}/config/services/run-all.sh`;
    if (!fs.existsSync(runAllPath)) return; // Optional
    
    const content = fs.readFileSync(runAllPath, 'utf-8');

    expect(content).toMatch(/^#!/);
    expect(content).toContain('set -e');
  });

  it('should have environment file with all variables', () => {
    const envPath = `${PROJECT_ROOT}/config/env.example`;
    if (!fs.existsSync(envPath)) return; // Optional
    
    const content = fs.readFileSync(envPath, 'utf-8');

    const requiredVars = [
      'TAILSCALE_TOKEN',
      'LEGGION_WHISPER_TOKEN',
      'VOXTYPE_AUTH_TOKEN',
      'WHISPER_MAIN_MODEL',
      'WHISPER_FALLBACK_MODEL',
    ];

    for (const varName of requiredVars) {
      expect(content).toContain(varName);
    }
  });

  it('should have fallback model configured', () => {
    const serverConfigPath = `${PROJECT_ROOT}/config/tailscale/server.toml`;
    
    if (!fs.existsSync(serverConfigPath)) return; // Optional
    
    const content = fs.readFileSync(serverConfigPath, 'utf-8');
    expect(content).toContain('fallback_model');
  });

  it('should validate authentication flow', () => {
    const envPath = `${PROJECT_ROOT}/config/env.example`;
    if (!fs.existsSync(envPath)) return; // Optional
    
    const voxtypeConfigPath = `${PROJECT_ROOT}/config/hyprwhspr/voxtype.toml`;
    if (!fs.existsSync(voxtypeConfigPath)) return; // Optional
    
    const envContent = fs.readFileSync(envPath, 'utf-8');
    const voxtypeContent = fs.readFileSync(voxtypeConfigPath, 'utf-8');

    // Token is stored in env.example but validation config is in voxtype.toml
    expect(voxtypeContent).toContain('token_required = true');
  });

  it('should have paste handler with validation', () => {
    const voxtypeConfigPath = `${PROJECT_ROOT}/config/hyprwhspr/voxtype.toml`;
    if (!fs.existsSync(voxtypeConfigPath)) return; // Optional
    
    const content = fs.readFileSync(voxtypeConfigPath, 'utf-8');

    expect(content).toContain('max_file_size_mb');
    expect(content).toContain('allowed_extensions');
  });

  it('should have Tailscale network settings', () => {
    const clientConfigPath = `${PROJECT_ROOT}/config/tailscale/client.toml`;
    if (!fs.existsSync(clientConfigPath)) return; // Optional
    
    const content = fs.readFileSync(clientConfigPath, 'utf-8');

    expect(content).toContain('tailscale');
  });
});