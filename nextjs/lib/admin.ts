import type { NextRequest } from 'next/server'
import { createAdminClient } from './supabase-server'

const ADMIN_EMAILS = (process.env.ADMIN_EMAILS || '').split(',').map((e) => e.trim()).filter(Boolean)

export async function requireAdmin(req: NextRequest) {
  const authHeader = req.headers.get('authorization')
  if (!authHeader?.startsWith('Bearer ')) return null

  const token = authHeader.replace('Bearer ', '')
  const supabaseAdmin = createAdminClient()

  const {
    data: { user },
  } = await supabaseAdmin.auth.getUser(token)

  if (!user) return null
  // No ADMIN_EMAILS means no admins, not everyone
  if (!user.email_confirmed_at || !ADMIN_EMAILS.includes(user.email || '')) return null

  return user
}
