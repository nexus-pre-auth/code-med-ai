import Anthropic from '@anthropic-ai/sdk'
import { CLAUDE_MODEL } from './claude'
import type { Message } from './supabase'

export async function getRecentSessionSummary(
  supabaseAdmin: ReturnType<typeof import('./supabase-server').createAdminClient>,
  userId: string,
  currentSessionId: string
): Promise<string> {
  const { data } = await supabaseAdmin
    .from('chat_sessions')
    .select('summary, context, updated_at')
    .eq('user_id', userId)
    .neq('id', currentSessionId)
    .not('summary', 'is', null)
    .order('updated_at', { ascending: false })
    .limit(3)

  if (!data?.length) return ''

  return `Recent sessions:\n${data
    .map((s) => `- ${s.context || 'General RCM'}: ${s.summary}`)
    .join('\n')}`
}

export async function generateSessionSummary(
  anthropic: Anthropic,
  messages: Message[]
): Promise<string> {
  if (messages.length < 2) return ''

  const convo = messages
    .slice(-6)
    .map((m) => `${m.role}: ${m.content}`)
    .join('\n')

  try {
    const res = await anthropic.messages.create({
      model: CLAUDE_MODEL,
      max_tokens: 2000, // includes thinking
      output_config: { effort: 'low' },
      messages: [
        {
          role: 'user',
          content: `Summarize this RCM conversation in one sentence. Focus on the main problem and any resolution. Do not include patient names or member IDs.\n\n${convo}`,
        },
      ],
    })

    return res.content.map((b) => (b.type === 'text' ? b.text : '')).join('')
  } catch (err) {
    console.error('Summary generation error:', err)
    return ''
  }
}
