from langchain_core.runnables import Runnable
from app.core.groq_llm import groq_chat


class GroqLLM(Runnable):
    """
    LangChain Runnable wrapper for Groq LLM.
    Implements the Runnable interface for seamless integration.
    """

    def invoke(self, input, config=None):
        """
        Invoke the LLM with input data.
        
        Args:
            input: Can be a dict with "input" key or any other type (will be converted to string)
            config: Optional configuration dict
            
        Returns:
            LLM response string
        """
        if isinstance(input, dict):
            prompt = input.get("input", str(input))
        else:
            prompt = str(input)

        return groq_chat(prompt)
    
    def batch(self, inputs, config=None, **kwargs):
        """
        Process multiple inputs in batch.
        
        Args:
            inputs: List of inputs
            config: Optional configuration dict
            
        Returns:
            List of responses
        """
        return [self.invoke(inp, config) for inp in inputs]
    
    def stream(self, input, config=None, **kwargs):
        """
        Stream output (for now, returns single result as single-item generator).
        
        Args:
            input: Input data
            config: Optional configuration dict
            
        Yields:
            Response chunks
        """
        yield self.invoke(input, config)
    
    def get_input_schema(self):
        """Get input schema (optional)."""
        from pydantic import BaseModel, Field
        
        class GroqLLMInput(BaseModel):
            text: str = Field(description="Input text to process")
        
        return GroqLLMInput
    
    def get_output_schema(self):
        """Get output schema (optional)."""
        from pydantic import BaseModel
        
        class GroqLLMOutput(BaseModel):
            result: str
        
        return GroqLLMOutput