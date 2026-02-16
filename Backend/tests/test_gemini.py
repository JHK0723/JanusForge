import google.generativeai as genai
import sys
import os

sys.path.append(os.path.dirname(os.path.dirname(__file__)))

from config import GEMINI_API_KEY

def run_test():

    print("Initializing Gemini...")

    genai.configure(api_key=GEMINI_API_KEY)

    print("Creating model...")

    model = genai.GenerativeModel(model_name="gemini-2.5-flash")

    print("Sending request...")

    response = model.generate_content(
        "Say hello in one sentence."
    )

    print("\nGemini response:")
    print(response.text)


if __name__ == "__main__":
    run_test()
