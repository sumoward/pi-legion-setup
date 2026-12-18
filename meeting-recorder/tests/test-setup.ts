/**
 * Test setup file - runs before tests to configure mocking and environment
 */

// Mock fetch for tests - real requests only when server is available
// Note: We use typeof window.Response if available, else fallback to global Response
const MockResponse = typeof window !== "undefined" 
  ? (window as any).Response || Object
  : class MockResponse {
    constructor(
      private status: number,
      public ok?: boolean,
      public statusText?: string,
      public headers?: Record<string, string>,
      private body?: string | Uint8Array,
      private jsonBody?: any
    ) {}
    
    async json(): Promise<any> { return this.jsonBody; }
    text(): Promise<string> { return Promise.resolve(this.body as string); }
  };

global.Response = MockResponse || Response;

global.fetch = async (input: any, options?: any) => {
  const shouldMock = input instanceof URL 
    ? false // Real server request - pass through
    : !process.env.WHISPER_REAL; // Mock unless WHISPER_REAL is set
  
  if (shouldMock) {
    // Simulate real Whisper response for development testing
    return new (global.Response as any)(200, true, { "Content-Type": "application/json" }, undefined, undefined, {
      text: "This is a simulated transcript from development mode. This is the second sentence of our mock transcript.",
      duration: 12.5,
      model: "large-v3-turbo",
      words: [
        { word: "this", start: 0, end: 0.1 },
        { word: "is", start: 0.1, end: 0.2 },
        { word: "a", start: 0.2, end: 0.3 },
      ]
    });
  }
  
  // Real fetch - server must be running
  const response = await (fetch as any)(input, options);
  return response;
};

console.log(`Test environment initialized (WHISPER_REAL=${process.env.WHISPER_REAL || "false"})`);

export type { MockResponse };
