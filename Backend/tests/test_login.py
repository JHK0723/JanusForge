from supabase import create_client
from config import SUPABASE_URL, SUPABASE_ANON_KEY

supabase = create_client(
    SUPABASE_URL,
    SUPABASE_ANON_KEY
)

response = supabase.auth.sign_in_with_password({

    "email": "test@email.com",
    "password": "password123"

})

print(response.session.access_token)
