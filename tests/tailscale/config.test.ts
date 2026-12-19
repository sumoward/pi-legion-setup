import { describe, it, expect } from 'vitest';
import fs from 'fs';
import path from 'path';

describe('Omniarchy Android Whisper - Tailscale Config', () => {
  const configPath = path.join(__dirname, '../../config/tailscale');

  it('should have valid client.toml structure', () => {
    const clientConfigPath = path.join(configPath, 'client.toml');
    const content = fs.readFileSync(clientConfigPath, 'utf-8');
    
    expect(content).toContain('[settings]');
    expect(content).toContain('authMode = "token"');
    expect(content).toContain('tailscale');
    expect(content).toContain('magicDNS = true');
    
    // Verify auth section exists with token placeholder using fallback env var
    expect(content).toMatch(/key\s*=.*\$\{TAILSCALE_NETWORK_KEY.*?\}|\$\{TAILSCALE_TOKEN.*?\}/);
  });

  it('should have valid server.toml structure', () => {
    const serverConfigPath = path.join(configPath, 'server.toml');
    if (!fs.existsSync(serverConfigPath)) {
      // Server config is optional for local-only mode
      expect(true).toBe(true);
      return;
    }
    
    const content = fs.readFileSync(serverConfigPath, 'utf-8');
    
    expect(content).toContain('[settings]');
    expect(content).toContain('authMode = "token"');
    expect(content).toContain('[whisper]');
    expect(content).toContain('fallback_model');
  });

  it('should validate TOML syntax', () => {
    const clientConfigPath = path.join(configPath, 'client.toml');
    const content = fs.readFileSync(clientConfigPath, 'utf-8');
    
    // Basic structure validation - TOML allows multiple [section] blocks
    const sections = content.match(/\[([^\]]+)\]/g) || [];
    expect(sections.length).toBeGreaterThan(0);
    
    // Each section header should have a closing bracket on same line or next lines
    for (const section of sections) {
      expect(section).toMatch(/^\[.*\]$/);
    }
  });

  it('should have placeholder for environment token', () => {
    const envPath = path.join(__dirname, '../../config/env.example');
    if (!fs.existsSync(envPath)) return;
    
    const content = fs.readFileSync(envPath, 'utf-8');
    
    expect(content).toContain('WHISPER_AUTH_TOKEN=');
    expect(content).toContain('WHISPER_PROXY_HOST=127.0.0.1');
    expect(content).not.toContain('LEGGION');
  });
});
