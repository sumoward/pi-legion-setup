/**
 * Test setup file - runs before tests to configure mocking and environment
 */

// Mock fetch for tests - real requests only when server is available
global.fetch = async (url: string, options?: any) => {
  // Only mock when no server or in development mode
  const shouldMock = url.includes("localhost") && !process.env.WHISPER_REAL;
  
  if (shouldMock) {
    // Simulate real Whisper response for development testing
    return {
      ok: true,
      status: 200,
      json: async () => ({
        text: "This is a simulated transcript from development mode. This is the second sentence of our mock transcript.",
        duration: 12.5,
        model: "large-v3-turbo",
        words: [
          { word: "this", start: 0, end: 0.1 },
          { word: "is", start: 0.1, end: 0.2 },
          { word: "a", start: 0.2, end: 0.3 },
        ],
      }),
      text: async () => 
        JSON.stringify({
          text: "This is a simulated transcript from development mode. This is the second sentence of our mock transcript.",
          duration: 12.5,
          model: "large-v3-turbo",
          words: [
            { word: "this", start: 0, end: 0.1 },
            { word: "is", start: 0.1, end: 0.2 },
            { word: "a", start: 0.2, end: 0.3 },
          ],
        }),
    };
  }
  
  // Real fetch - server must be running
  const response = await fetch(url, options);
  return response;
};

console.log(`Test environment initialized (WHISPER_REAL=${process.env.WHISPER_REAL || "false"})`);
