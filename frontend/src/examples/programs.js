export const programs = {
  factorial: {
    label: 'Recursive factorial',
    source: [
      'def factorial(n):',
      '    if n <= 1:',
      '        return 1',
      '    return n * factorial(n - 1)',
      '',
      'numbers = [3, 4, 5]',
      '',
      'for num in numbers:',
      '    print(factorial(num))',
      '',
    ].join('\n'),
  },
  lists: {
    label: 'List mutation',
    source: [
      'numbers = [3, 4, 5]',
      'alias = numbers',
      'alias[1] = 9',
      'print(numbers)',
      '',
    ].join('\n'),
  },
  loops: {
    label: 'Nested loops',
    source: [
      'total = 0',
      'for row in range(3):',
      '    column = 0',
      '    while column < 2:',
      '        total = total + row + column',
      '        column = column + 1',
      'print(total)',
      '',
    ].join('\n'),
  },
  diagnostic: {
    label: 'Runtime diagnostic',
    source: ["print('Before the error')", 'print(8 / 0)', ''].join('\n'),
  },
}
